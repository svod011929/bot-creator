"""Network controls for advertisers, owners and administrators."""

import re
from html import escape

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child import ads as a
from child import ads_ui as ui
from child.ui import btn, ikb, show
from creator import ad_network as net
from creator.money import rub


def button(label, path):
    return btn(label, "net:" + path)


def back():
    return [button("‹ Сеть", "home")]


def label(bot):
    return f"@{bot['username']}" if bot["username"] else f"Бот №{bot['id']}"


async def home(target, app, uid, page=0):
    db = app.db
    bots = db.all(
        """SELECT b.id,b.username,s.bot FROM bots b LEFT JOIN net_sites s ON b.id=s.bot AND s.owner=b.owner_id
              WHERE b.owner_id=? AND b.deleted=0 AND b.template IN ('refbot','microtasks','clicker','starbot')
              ORDER BY b.id DESC LIMIT 7 OFFSET ?""",
        uid,
        page * 6,
    )
    count, income = db.one("SELECT count(*),coalesce(sum(publisher),0) FROM net_sources WHERE owner=? AND paid IS NOT NULL", uid)
    pending = db.scalar(
        """SELECT count(*) FROM net_sources n JOIN ad_reports r ON n.report=r.id
                         WHERE n.owner=? AND r.status='pending'""",
        uid,
    )
    text = (
        f"🌐 <b>Сеть Креатора</b> · {'работает' if net.opened(db) else 'пауза'}\n\n"
        f"Ваш доход · {rub(income)}\nОплачено · {count}   На проверке · {pending}\n\n"
        "Сетевые заказы показываются в разделе заданий подключённых ботов. "
        "Из каждых 100 ₽ за выполнение 75 ₽ получает исполнитель, 20 ₽ — владелец, 5 ₽ — Креатор. "
        "Платные ОП подключаются отдельно. С подписки 80% получает площадка и 20% Креатор. "
        "Все суммы начисляются на рублёвый баланс Креатора.\n\n"
        "Выберите площадку для подключения или настройки."
    )
    rows = []
    if net.opened(db):
        rows.append([button("📌 Купить обязательные подписки", "op")])
        rows.append([button("＋ Сетевая кампания", "new")])
    for bot in bots[:6]:
        rows.append([button(("🟢 " if bot["bot"] else "○ ") + label(bot), f"site:{bot['id']}")])
    if not bots:
        text += "\nПоддерживаются RefBot, RefStars, Clicker и Microtasks."
    nav = []
    if page:
        nav.append(button("‹ Назад", f"page:{page - 1}"))
    if len(bots) > 6:
        nav.append(button("Далее ›", f"page:{page + 1}"))
    rows.append([btn("📈 Мой доход", "mon:home:30"), ui.b("О бирже", "help")])
    rows.extend([nav, [ui.b("Мои кампании", "mine:0"), btn("Операции", "cab:h:ads:0")]])
    if app.is_owner(uid):
        rows.append([button("Управление сетью", "admin")])
    await show(target, text, ikb(*rows, ui.back()))


async def site_view(cb, app, uid, bid):
    db = app.db
    s = net.site(db, bid, uid)
    bot = db.raw.bot(bid)
    pending, count, income = db.one(
        """SELECT coalesce(sum(r.status='pending'),0),count(n.paid),
                coalesce(sum(CASE WHEN n.paid IS NOT NULL THEN publisher ELSE 0 END),0)
                FROM net_sources n JOIN ad_reports r ON r.id=n.report WHERE n.owner=? AND n.bot=?""",
        uid,
        bid,
    )
    text = (
        f"<b>{escape(label(bot))}</b> · {'подключён' if s else 'отключён'}\n"
        f"Оплачено · {count}   Ожидают · {pending}\nДоход · {rub(income)}\n\n"
        "При открытии заданий бот передаёт Креатору Telegram ID для подбора и исключения повторов. "
        "Исполнитель переходит в Креатор. За принятое выполнение вы получаете 20%. "
        "Показы и переходы сами по себе не оплачиваются."
    )
    rows = []
    if s:
        if not net.opened(db):
            text += "\n\nСеть приостановлена администратором."
        elif not net.active_site(db, bid):
            text += "\n\nПоказы начнутся после запуска бота."
        text += f"\n\nФорматы · {'автопроверка' if s['auto_only'] else 'все'}\nВаш минимум · {rub(s['minimum'])}"
        active=db.scalar("SELECT 1 FROM op_sites WHERE bot=?",bid)
        text+="\nОП при входе: 80% вам, 20% Креатору. Для проверки передаётся Telegram ID."
        rows.append([button("ОП включены · отключить" if active else "Включить ОП",f"{'opoff' if active else 'opon'}:{bid}")])
        if active:
            text+="\nОП включены. Минимум применяется к вашей доле за подписку и за задание."
        rows.extend(
            [
                [
                    button(
                        "Все форматы" if s["auto_only"] else "Только автопроверка", f"{'any' if s['auto_only'] else 'auto'}:{bid}"
                    )
                ],
                [button(txt, f"min{n}:{bid}") for txt, n in [("Без минимума", 0), ("от 1 ₽", 100), ("от 5 ₽", 500)]],
                [button("Отключить", f"leave:{bid}")],
            ]
        )
    else:
        rows.append([button("Подключить к сети", f"join:{bid}")])
    rows.append([btn("📈 Доход бота",f"mon:bot:{bid}:30")])
    await show(cb, text, ikb(*rows, back()))


async def admin(cb, app, uid):
    from creator.ui import ikb
    a.need(app.is_owner(uid))
    db = app.db
    on = db._meta("net:active") == "1"
    sites = db.scalar("SELECT count(*) FROM net_sites")
    orders, offers = db.one("SELECT count(*),coalesce(sum(offers),0) FROM net_orders")
    op_sites = db.scalar("SELECT count(*) FROM op_sites")
    paid, lost = db.one("SELECT count(*),count(lost) FROM op_paid")
    done, worker, partner, fees = db.one("""SELECT count(*),
         coalesce(sum(CASE WHEN EXISTS(SELECT 1 FROM op_orders WHERE campaign=c.id) THEN 0 ELSE c.reward END),0),
         coalesce(sum(n.publisher),0),
         coalesce(sum(f.amount),0) FROM net_sources n JOIN ad_campaigns c ON n.campaign=c.id
         JOIN exchange_fees f ON f.report=n.report WHERE n.paid IS NOT NULL""")
    await show(
        cb,
        f"<b>Сеть · {'включена' if on else 'выключена'}</b>\nБиржа · {'открыта' if a.enabled(db) else 'пауза'}"
        f"\n\nПодключено ботов · {sites}\nКампаний всего · {orders}\nВыдач заданий и ОП · {offers}\nОплачено · {done}"
        f"\nОП · площадок {op_sites} · оплачено подписок {paid} · замечено отписок {lost}"
        f"\nОборот · {rub(worker + partner + fees)}\nИсполнители · {rub(worker)}\nПлощадки · {rub(partner)}"
        f"\nКреатор · {rub(fees)}\n\nДля показов должны работать и сеть, и биржа. "
        "На паузе доступны проверка принятых отчётов и возвраты.",
        ikb(
            [button("Приостановить сеть" if on else "Включить сеть", f"switch:{int(not on)}")],
            [ui.b("Модерация", "mod:0"), ui.b("Кампании", "all:0")],
            [ui.b("Настройки биржи", "settings"), btn("Монетизация", "a:g:integ")],
            back(),
        ),
    )


def register(r, app):
    db = app.db

    @r.message(Command("network"))
    async def entry(m: Message, state: FSMContext):
        await state.clear()
        await home(m, app, m.from_user.id)

    @r.callback_query(F.data.startswith("net:"))
    async def handle(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        uid = cb.from_user.id
        action, _, arg = cb.data[4:].partition(":")
        try:
            a.account(db, uid)
            await state.clear()
            if action == "home":
                return await home(cb, app, uid)
            if action == "admin":
                return await admin(cb, app, uid)
            if action == "switch":
                a.need(app.is_owner(uid) and arg in ("0", "1"))
                with db.tx():
                    db._set_meta("net:active", arg)
                    db.raw.log_admin(uid, "exchange", "network", arg)
                return await admin(cb, app, uid)
            if action=="op":
                a.need(net.opened(db))
                return await ui.prompt(cb,state,"title","📌 ОП · добавьте Креатора администратором публичного канала. "
                    "Введите название кампании до 60 символов.",draft={"kind":"channel","network":True,"op":True})
            if action == "new":
                a.need(net.opened(db), "Сеть на паузе.")
                return await show(
                    cb,
                    "<b>Сетевая кампания</b>\nЗадания распределяются по подключённым ботам. "
                    "Для автопроверки добавьте главного бота Креатора администратором.",
                    ikb(*[[button(title, "kind:" + key)] for key, title in a.KINDS.items()], back()),
                )
            if action == "kind":
                a.need(arg in a.KINDS and net.opened(db))
                return await ui.prompt(
                    cb,
                    state,
                    "title",
                    "🌐 Введите заголовок сетевого задания до 60 символов.",
                    draft={"kind": arg, "network": True},
                )
            if action == "take":
                a.need(re.fullmatch("[a-zA-Z0-9_-]{24}", arg))
                cid = net.activate(db, uid, arg)
                return await app.job(cb, uid, cid)
            a.need(re.fullmatch("[0-9]{1,16}", arg))
            bid = int(arg)
            if action == "page":
                a.need(bid < 10**9)
                return await home(cb, app, uid, bid)
            if action != "site":
                with db.tx():
                    net.configure(db, bid, uid, action)
                    if action in ("join", "leave","opon","opoff"):
                        app.ctx.sup.write_files(bid)
            return await site_view(cb, app, uid, bid)
        except a.Invalid as exc:
            await cb.message.answer(escape(str(exc)), reply_markup=ikb(back()))
        except OSError:
            await cb.message.answer("Не удалось обновить настройки бота. Проверьте конфигурацию.", reply_markup=ikb(back()))
