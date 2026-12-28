"""Public marketplace, attached only to Creator's private-chat dispatcher."""

import re
from html import escape
from urllib.parse import urlencode

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child import ads as a
from child import ads_ui as ui
from child.ads_ui import b, back, navigation
from child.ui import btn, ikb, show, url_btn
from creator import ad_network as net
from creator import ad_network_ui as network_ui
from creator.db import now
from creator.exchange import Exchange
from creator.handlers.access import own_private_chat
from creator.money import rub


class Market(Exchange):
    async def home(self, target, uid, section="home"):
        from creator.ui import ikb as owner_kb
        db = self.db
        text, held = self.summary(uid)
        rows = []
        if not a.enabled(db):
            text += "\n\nПриём кампаний и новых выполнений приостановлен. Проверка и возвраты доступны."
        if section == "place":
            if a.enabled(db):
                rows.append([b("＋ На бирже", "new")])
                if net.opened(db):
                    rows.append([network_ui.button("＋ В сети", "new")])
            rows.extend([[b("Мои кампании", "mine:0"), b(f"Проверить · {held}", "queue:0")],
                         [b("История бюджета", "ledger:0"), b("Правила", "help")]])
            text = "📣 <b>Разместить рекламу</b>\nПрямой заказ на бирже или распределение по ботам сети.\n\n" + text
        elif section == "earn":
            rows = [[b("🔎 Найти задания", "jobs:0"), b("⭐ Избранные", "list:saved:new:0")],
                    [b("Мои отклики", "history:0"), b("Баланс и вывод", "wallet")]]
            text = "🔎 <b>Заработать на заданиях</b>\n\n" + text
        elif section == "business":
            rows = [[network_ui.button("🌐 Подключить бота", "home"), btn("📈 Доходы", "mon:home:30")],
                    [btn("💰 Настроить заработок", "hub:pick:earn:0")]]
            text = "🤖 <b>Заработать на ботах</b>\nВыберите бота для настройки или откройте общую статистику."
        else:
            rows = [[b("📣 Разместить рекламу", "place")],
                    [b("🔎 Задания", "earn"), b("🤖 Доход с ботов", "business")],
                    [b("Мои кампании", "mine:0"), b(f"Проверить · {held}", "queue:0")],
                    [network_ui.button("🌐 Сеть и ОП", "home"), b("Правила", "help")]]
            header, _, detail = text.partition("\n\n")
            text = header.replace("Рекламная биржа", "Реклама и заработок") + "\n\n" + (
                "<blockquote expandable>Рекламная биржа\n" + detail + "</blockquote>"
            )
        if section != "home":
            rows.append([b("← К рекламе", "home"), btn("🏠 Главная", "home:main")])
            return await show(target, text, owner_kb(*rows))
        if self.is_owner(uid):
            count = db.scalar("SELECT count(*) FROM ad_campaigns WHERE status='review'")
            disputes = db.scalar("""SELECT count(*) FROM exchange_cases e JOIN ad_reports r ON e.report=r.id
                                  WHERE r.status='pending'""")
            rows.extend(
                [
                    [b(f"Модерация · {count}", "mod:0"), b(f"Арбитраж · {disputes}", "cases:0")],
                    [b("Управление биржей", "settings")],
                ]
            )
        rows.append([btn("🏠 Главная", "home:main")])
        await show(target, text, owner_kb(*rows))

    async def settings(self, target, uid):
        from creator.ui import ikb
        a.need(self.is_owner(uid))
        db = self.db
        on = a.enabled(db)
        live, spent, reserve, paid = db.one("""SELECT coalesce(sum(status='live'),0),coalesce(sum(paid*(reward+fee)),0),
             coalesce(sum((qty-paid-returned)*(reward+fee)),0),coalesce(sum(paid),0) FROM ad_campaigns""")
        fees = db.scalar("SELECT coalesce(sum(amount),0) FROM exchange_fees")
        partner = db.scalar("SELECT coalesce(sum(publisher),0) FROM net_sources WHERE paid IS NOT NULL")
        overdue = db.scalar("SELECT count(*) FROM ad_reports WHERE status='pending' AND created<=?", now() - 172800)
        await show(
            target,
            f"<b>Управление биржей</b> · {'открыта' if on else 'пауза'}\n\n"
            f"Кампании в работе · {live}\nВ резерве · {rub(reserve)}\nВыполнено · {paid}\n"
            f"Оборот · {rub(spent)}\nИсполнители · {rub(spent - fees - partner)}\n"
            f"Владельцы ботов · {rub(partner)}\nКомиссия Креатора · {rub(fees)}\n\n"
            f"Прямые кампании · {a.rate(db)}% сверх награды, с округлением до копеек. "
            "Старые кампании сохраняют согласованную цену. Пауза блокирует новые заказы и отклики.",
            ikb(
                [b("Пауза" if on else "Открыть биржу", f"open:{int(not on)}")],
                [b(f"{n}%", f"rate:{n}") for n in a.RATES],
                [b("Все кампании", "all:0"), b("Модерация", "mod:0")],
                [b(f"Все отчёты · старше 48 ч — {overdue}", "audit:0")],
                [b("Арбитраж", "cases:0"), network_ui.button("🌐 Сеть", "admin")],
                [btn("📈 Монетизация", "a:g:integ"), b("К бирже", "home")],
            ),
        )

    async def catalog(self, target, uid, kind, sort, page):
        rows = []
        jobs = self.browse(uid, kind, sort, page)
        name = {"saved": "Избранное", "all": "Все форматы", **a.KINDS}[kind]
        order = {"new": "сначала новые", "best": "по награде", "auto": "автопроверка"}[sort]
        text = [f"<b>{name}</b> · {order} · стр. {page + 1}"]
        if not jobs:
            text.append("Нет доступных заданий. Проверьте другой фильтр." if a.enabled(self.db) else "Биржа на паузе.")
        for c in jobs[:6]:
            text.append(
                f"<b>№{c['id']} · {escape(c['title'][:45])}</b>\n{a.KINDS[c['kind']]} · {ui.PROOF[c['proof']]} · мест {a.free(c)}"
            )
            rows.append([b(f"+{rub(c['reward'])} · {c['title'][:30]}", f"job:{c['id']}")])
        rows.extend(
            [
                navigation(f"list:{kind}:{sort}", page, len(jobs) > 6),
                [b("Формат", "filters"), b("Новые", f"list:{kind}:new:0"), b("Дороже", f"list:{kind}:best:0")],
                [b("Автопроверка", f"list:{kind}:auto:0"), b("⭐ Избранное", "list:saved:new:0")],
                back(),
            ]
        )
        await show(target, "\n\n".join(text), ikb(*rows))

    async def job(self, target, uid, cid, fav=None):
        saved = self.visit(uid, cid, fav)
        c = a.campaign(self.db, cid)
        paid, denied = self.db.one(
            """SELECT coalesce(sum(c.paid),0),coalesce(sum(
                     (SELECT count(*) FROM ad_reports r WHERE r.campaign=c.id AND r.status='denied')),0)
                     FROM ad_campaigns c WHERE c.client=?""",
            c["client"],
        )
        text = (
            ui.desc(self, c) + f"\nСвободно мест · {a.free(c)}\n\nРекламодатель оплатил {paid} выполнений. Отклонено · {denied}."
        )
        text += "\nМесто занимает принятый на проверку отчёт. Не передавайте пароли и платёжные данные."
        rows = [[url_btn("Перейти к заданию", c["url"])]] if c["url"] else []
        rows.extend(
            [
                [b("Проверить участие" if c["proof"] == "auto" else "Отправить отчёт", f"work:{cid}")],
                [b("Убрать из избранного" if saved else "⭐ Сохранить", f"{'unsave' if saved else 'save'}:{cid}")],
                [b("‹ Все задания", "jobs:0")],
                back(),
            ]
        )
        if net.order(self.db, cid):
            rows = [
                row for row in rows if not any((item.callback_data or "").startswith(("ad:save:", "ad:unsave:")) for item in row)
            ]
            text += "\n🌐 Награда зачисляется на баланс Креатора."
        await show(target, text, ikb(*rows))

    def campaign_info(self, c):
        cid = c["id"]
        if self.db.scalar("SELECT 1 FROM op_orders WHERE campaign=?",cid):
            lost=self.db.scalar("SELECT count(lost) FROM op_paid WHERE cid=?",cid)
            return f"\n📌 ОП · оплачено {c['paid']} · замечено отписок {lost}\nПроверка при повторном входе в течение суток.",[]
        views = self.db.scalar("SELECT count(*) FROM exchange_visits WHERE campaign=?", cid)
        workers = self.db.scalar("SELECT count(DISTINCT worker) FROM ad_reports WHERE campaign=?", cid)
        text = f"\n\nОткрыли карточку · {views}\nОтправили отчёт · {workers} чел."
        rows = []
        if net.order(self.db, cid):
            sites = self.db.scalar("SELECT count(DISTINCT bot) FROM net_sources WHERE campaign=?", cid)
            return text + f"\nБотов с отчётами · {sites}", rows
        name = self.ctx.bot_username.lstrip("@")
        if c["status"] == "live" and re.fullmatch("[a-zA-Z0-9_]{3,32}", name):
            url = f"https://t.me/{name}?start=job_{cid}"
            text += "\n" + url
            rows.append([url_btn("Поделиться заданием", "https://t.me/share/url?" + urlencode({"url": url, "text": c["title"]}))])
        return text, rows

    async def moderation(self, target, uid, page):
        from creator.ui import ikb

        a.need(self.is_owner(uid))
        items = self.db.all(
            "SELECT id, title FROM ad_campaigns WHERE status='review' ORDER BY id DESC LIMIT 6 OFFSET ?", page * 5
        )
        rows = [[b(f"№{item['id']} · {item['title'][:36]}", f"card:{item['id']}")] for item in items[:5]]
        text = f"<b>Модерация рекламы</b> · {page + 1}\n"
        text += "Выберите кампанию для проверки." if items else "На этой странице нет кампаний."
        await show(target, text, ikb(
            *rows, navigation("mod", page, len(items) > 5),
            [b("Настройки биржи", "settings"), b("Все кампании", "all:0")],
            [btn("← Реклама", "a:g:integ"), btn("🏠 Панель", "a:main")],
        ))

    async def cases(self, target, uid, page):
        from creator.ui import ikb
        a.need(self.is_owner(uid))
        items = self.db.all(
            """SELECT e.report,e.reason FROM exchange_cases e JOIN ad_reports r ON r.id=e.report
                   WHERE r.status='pending' ORDER BY e.created,e.report LIMIT 7 OFFSET ?""",
            page * 6,
        )
        rows = [[b(f"№{x['report']} · {x['reason'][:32]}", f"read:{x['report']}")] for x in items[:6]]
        await show(
            target,
            "<b>Арбитраж</b>\n" + ("Выберите спорный отчёт." if items else "Открытых споров нет."),
            ikb(*rows, navigation("cases", page, len(items) > 6), [btn("← Реклама", "a:g:integ"), btn("🏠 Панель","a:main")]),
        )


def build_market(ctx):
    r = Router(name="creator_exchange")
    app = Market(ctx)

    async def guard(handler, event, data):
        if not own_private_chat(event):
            if isinstance(event, CallbackQuery):
                await event.answer("Откройте личный чат.", show_alert=True)
            return
        current = await data["state"].get_state()
        if current and current not in (ui.Form.writing.state, ui.Form.preview.state):
            if isinstance(event, CallbackQuery):
                await event.answer("Завершите настройку или /cancel.", show_alert=True)
            else:
                await event.answer("Завершите настройку или /cancel.")
            return
        return await handler(event, data)

    r.message.middleware(guard)
    r.callback_query.middleware(guard)

    @r.message(Command("exchange", "ads"))
    async def enter(m: Message, state: FSMContext):
        await state.clear()
        await app.home(m, m.from_user.id)

    @r.callback_query(
        F.data.regexp(r"^ad:(?:home|place|earn|business|settings|open|rate|job|jobs|list|save|unsave|"
                      r"filters|wallet|help|mod|cases|escalate)(?:$|:)")
    )
    async def route(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        uid = cb.from_user.id
        cmd, _, arg = cb.data[3:].partition(":")
        try:
            a.account(app.db, uid)
            await state.clear()
            if cmd in {"home", "place", "earn", "business"}:
                return await app.home(cb, uid, cmd)
            if cmd == "settings":
                return await app.settings(cb, uid)
            if cmd == "wallet":
                from creator.handlers.cabinet import cabinet_view

                return await show(cb, *cabinet_view(ctx, uid))
            if cmd == "filters":
                return await show(
                    cb,
                    "Выберите формат",
                    ikb(
                        [b("Все форматы", "jobs:0")], *[[b(label, f"list:{key}:new:0")] for key, label in a.KINDS.items()], back()
                    ),
                )
            if cmd == "help":
                return await show(
                    cb,
                    "<b>Правила биржи</b>\n\n"
                    "Рекламодатель указывает награду и число мест. Биржа резервирует бюджет на балансе Креатора. "
                    "До публикации администратор проверяет условия. При отказе весь резерв возвращается.\n\n"
                    "Одно оплаченное выполнение на аккаунт в кампании. До пяти отчётов на проверке. "
                    "Для автопроверки добавьте главного бота Креатора администратором в публичный канал или группу. "
                    "Проверяется участие в момент нажатия.\n\n"
                    "Рекламодатель принимает отчёт или передаёт его в арбитраж с причиной. "
                    "Через 48 часов исполнитель может обратиться в арбитраж из раздела «Мои отклики». "
                    "При закрытии возвращается только свободный остаток. "
                    "Награды доступны к выводу по общим правилам Креатора.\n\n"
                    "Сетевые задания · 75% исполнителю, 20% владельцу, 5% Креатору. "
                    "Платные ОП · 80% владельцу и 20% Креатору. Проверка при повторном входе в течение суток. "
                    "Отписки фиксируются без возврата.",
                    ikb(back()),
                )
            if cmd == "list":
                a.need(re.fullmatch("[a-z]+:[a-z]+:[0-9]{1,8}", arg))
                kind, sort, page = arg.split(":")
                return await app.catalog(cb, uid, kind, sort, int(page))
            a.need(re.fullmatch("[0-9]{1,18}", arg))
            n = int(arg)
            if cmd in ("open", "rate"):
                with app.db.tx():
                    a.configure(app, uid, cmd, n)
                    ctx.db.log_admin(uid, "exchange", cmd, str(n))
                return await app.settings(cb, uid)
            if cmd == "escalate":
                client = app.escalate(uid, n)
                await app.notify(cb.bot, f"Истёк срок проверки отчёта №{n}", f"read:{n}", (uid, client))
                await ui.tell(cb.bot, client, f"Отчёт №{n} ожидает решения администратора.", "queue:0")
                return await show(cb, "Отчёт передан в арбитраж.", ikb(back()))
            if cmd == "mod":
                a.need(n < 10**9)
                return await app.moderation(cb, uid, n)
            if cmd == "cases":
                a.need(n < 10**9)
                return await app.cases(cb, uid, n)
            if cmd == "jobs":
                return await app.catalog(cb, uid, "all", "new", n)
            if cmd == "unsave":
                app.visit(uid, n, False)
                return await app.catalog(cb, uid, "saved", "new", 0)
            return await app.job(cb, uid, n, True if cmd == "save" else None)
        except a.Invalid as exc:
            await cb.message.answer(escape(str(exc)), reply_markup=ikb(back()))

    network_ui.register(r, app)
    ui.register(r, app)
    return r
