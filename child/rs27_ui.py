"""RefStars 7A.27 navigation for both interface modes."""

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from child import rs27 as service
from child import rs27_support as tickets
from child.inline_nav import menu_callback
from child.money import fmt
from child.rs27 import check, number
from child.ui import btn, copy_btn, ikb, show, url_btn
from child.withdrawals import is_owner
from child.workspace import plain, private_chat, valid_username

HOME = menu_callback("🏠 Главная")
ADMIN = "adm:main"
PROMPTS = {
    "bonus": "Введите стартовую награду, например 0,50. Ноль отключает новые назначения. Уже назначенные награды сохранятся.",
    "step": "Сколько новых подтверждённых друзей нужно за подарок? 0 ставит программу на паузу. "
    "Начатый этап сохраняет свою цель. Новый шаг действует со следующего этапа.",
    "links": "Отправьте до 50 уникальных ссылок https://t.me/ по одной на строку. "
    "Используйте ссылки для получения подарка. Ссылка на карточку NFT сама по себе не передаёт право владения.",
    "code": "Код, награда, лимит, срок в часах, минимум подтверждённых друзей, ID получателя.\n"
    "<code>STAR 1,25 100 48 2 0</code>\nЛичный код — <code>VIP 5 1 24 0 123456</code>\n"
    "Последние три поля можно пропустить. 0 снимает соответствующее ограничение. "
    "Код — от 3 до 20 латинских букв, цифр или знаков подчёркивания.",
}


class RefStarsCampaignInput(StatesGroup):
    input = State()


def shortcuts(app, uid, *, alerts_only=False):
    db = app.db
    unread = db.scalar("SELECT count(*) FROM rs27_tickets WHERE uid=? AND unread=1", uid)
    row = [] if alerts_only and not unread else [btn("💬 Поддержка" + (f" · {unread}" if unread else ""), "r7:box:mine:0")]
    if (
        service.config(db)["step"]
        or db.scalar("SELECT 1 FROM rs27_wins WHERE uid=? LIMIT 1", uid)
        or db.scalar("SELECT 1 FROM rs27_progress WHERE uid=?", uid)
    ):
        pending = db.scalar("SELECT 1 FROM rs27_wins WHERE uid=? AND claimed IS NULL LIMIT 1", uid)
        if pending or not alerts_only:
            row.insert(0, btn("🎉 Забрать подарок" if pending else "🎁 NFT за друзей", "r7:gifts:0"))
    return row


def settings(app):
    db = app.db
    cfg = service.config(db)
    n, total = db.one("SELECT count(*),coalesce(sum(amount),0) FROM rs27_start WHERE paid IS NOT NULL")
    free = service.stock(db)
    issued, pending = db.one("SELECT count(claimed),count(*)-count(claimed) FROM rs27_wins")
    step = cfg["step"] or "выключено"
    text = (
        f"🎁 <b>Награды RefStars</b>\n\nСтарт: {fmt(cfg['bonus'])} {plain(app.currency, 40)}"
        f" · начислений {n} на сумму {fmt(total)}\nТолько новым участникам после проверки доступа.\n\n"
        f"Друзей за NFT: {step}\nСвободных ссылок: {free}\nОжидают получения: {pending}\n"
        f"Выдано ссылок: {issued}\n\nУчитываются подтверждения с момента включения. "
        "Ссылки выдаются по очереди. Бот не проверяет передачу NFT."
    )
    if not free and (cfg["step"] or pending):
        text += "\n⚠️ Запас пуст. Пополните его для выдачи."
    return text, ikb(
        [btn("Стартовая награда", "r7:bonus"), btn("Шаг NFT", "r7:step")],
        [btn("Загрузить ссылки", "r7:links"), btn("Запас", "r7:stock:0")],
        [btn("Выдачи", "r7:log:0"), btn("Админка", ADMIN)],
    )


def inventory(db, mode, page):
    rows = []
    if mode == "stock":
        items = db.all("SELECT id,url FROM rs27_tokens WHERE issued IS NULL ORDER BY id LIMIT 7 OFFSET ?", page * 6)
        for i in items[:6]:
            rows.append([btn(f"Снять №{i['id']} · …{i['url'][-16:]}", f"r7:remove:{i['id']}")])
        title = "Свободные ссылки · можно снять с выдачи"
    else:
        items = db.all("SELECT * FROM rs27_wins ORDER BY id DESC LIMIT 7 OFFSET ?", page * 6)
        title = "Журнал подарков"
        for i in items[:6]:
            state = "Выдана ссылка" if i["claimed"] else "Ожидает"
            title += f"\n№{i['id']} · {i['uid']} · {state}"
    rows.extend(tickets.pages("r7:" + mode, page, len(items) > 6))
    return title if items else "Пока пусто.", ikb(*rows, [btn("К наградам", "r7:settings")])


def gifts(db, uid, page):
    items = db.all("SELECT * FROM rs27_wins WHERE uid=? ORDER BY id DESC LIMIT 7 OFFSET ?", uid, page * 6)
    rows = []
    for i in items[:6]:
        label = "Открыть" if i["claimed"] else "Забрать"
        rows.append([btn(f"{label} подарок №{i['id']}", f"r7:take:{i['id']}")])
    rows.extend(tickets.pages("r7:gifts", page, len(items) > 6))
    text = (
        "🎁 <b>NFT за друзей</b>\n"
        + service.progress(db, uid)
        + "\n\nЗа каждый этап вы получаете отдельную ссылку от владельца. "
        "Для получения откройте её. Никому не передавайте пароль или код входа."
    )
    return text, ikb(*rows, [btn("🏠 Главная", HOME)])


def campaigns(db, page):
    items = db.all("SELECT code FROM rs27_promos ORDER BY rowid DESC LIMIT 7 OFFSET ?", page * 6)
    rows = [[btn("Создать с условиями", "r7:code")]]
    for i in items[:6]:
        p = service.promo(db, i["code"])
        rows.append([btn(f"{p['code']} · {service.status(p)} · {p['used']}/{p['quota']}", "r7:info:" + p["code"])])
    rows.extend(tickets.pages("r7:codes", page, len(items) > 6))
    return "🎟 <b>Промокоды с условиями</b>\nОдна активация на участника.", ikb(*rows, [btn("К кодам", "rs:codes:0")])


def detail(app, code):
    p = service.promo(app.db, code)
    check(p)
    expires = tickets.date(p["expires"]) + " UTC" if p["expires"] else "без срока"
    link = f"https://t.me/{app.username}?start=promo_{code}" if valid_username(app.username) else None
    text = (
        f"🎟 <code>{code}</code> · {service.status(p)}\nНаграда: {fmt(p['amount'])} {plain(app.currency, 40)}"
        f"\nИспользовано: {p['used']} из {p['quota']} · начислено {fmt(p['used'] * p['amount'])}"
        f"\nДействует до: {expires}\nДрузей: {p['minimum']}\nПолучатель: {p['target'] or 'любой'}"
    )
    rows = []
    if link:
        text += f"\n\n<code>{link}</code>"
        rows.append([copy_btn("Скопировать ссылку", link)])
    if service.status(p) in ("Активен", "На паузе"):
        rows.append([btn("Возобновить" if p["paused"] else "Приостановить", f"r7:pause:{code}:{1 - p['paused']}")])
    return text, ikb(*rows, [btn("Все кампании", "r7:codes:0")])


def valid(msg, uid):
    return isinstance(msg, Message) and private_chat(msg.chat.type, msg.chat.id, uid)


def router(app):
    rt, db = Router(name="rs27"), app.db

    @rt.message(Command("support"), StateFilter(None))
    async def support(msg: Message):
        uid = msg.from_user.id
        if valid(msg, uid) and db.user(uid):
            await show(msg, *tickets.inbox(app, uid, "mine", 0, HOME))

    @rt.message(RefStarsCampaignInput.input)
    async def receive(msg: Message, state: FSMContext):
        uid = msg.from_user.id
        if not valid(msg, uid) or not db.user(uid):
            return
        data = await state.get_data()
        kind = data.get("r7")
        text = (msg.text or "").strip()
        try:
            check(not text.startswith("/"), "Сначала завершите ввод.")
            if kind == "reply":
                scope = data["scope"]
                photo = msg.photo[-1].file_id if msg.photo else None
                check(not msg.media_group_id, "Отправляйте фото по одному.")
                tid = tickets.send(
                    app, uid, scope, data["tid"], text or (msg.caption if photo else "") or "", photo, msg.message_id
                )
                await state.clear()
                delivered = await tickets.notify(app, msg.bot, uid, scope, tid, "новое сообщение")
                view = tickets.thread(app, uid, scope, tid, 0)
                if not delivered:
                    view = ("Уведомление не доставлено. Сообщение сохранено.\n" + view[0], view[1])
            else:
                check(is_owner(app, uid), "Только владелец.")
                check(text, "Отправьте текст.")
                if kind == "code":
                    view = detail(app, service.new_code(db, text))
                else:
                    if kind == "bonus":
                        db.exec("UPDATE rs27_config SET bonus=?", service.money(text))
                    elif kind == "step":
                        db.exec("UPDATE rs27_config SET step=?", number(text))
                    elif kind == "links":
                        service.load_links(db, text)
                    else:
                        raise ValueError("Откройте настройки заново.")
                    view = settings(app)
        except ValueError as exc:
            return await msg.answer(plain(exc, 250) + "\n/cancel — отмена")
        await state.clear()
        await show(msg, *view)

    @rt.callback_query(F.data.startswith("r7:"))
    async def action(cb: CallbackQuery, state: FSMContext):
        uid, parts = cb.from_user.id, cb.data.split(":")[1:]
        try:
            check(valid(cb.message, uid) and db.user(uid), "Откройте /start в личном чате.")
            check(not await state.get_state(), "Сначала завершите ввод или нажмите /cancel.")
            if parts[0] not in ("box", "reply", "thread", "close", "reopen", "photo", "gifts", "take"):
                check(is_owner(app, uid), "Только владелец.")
            match parts:
                case ["settings"]:
                    view = settings(app)
                case [kind] if kind in PROMPTS:
                    await state.set_state(RefStarsCampaignInput.input)
                    await state.set_data({"r7": kind})
                    view = PROMPTS[kind] + "\n/cancel — отмена", ikb([btn("В меню", HOME)])
                case ["stock" | "log" as mode, page]:
                    view = inventory(db, mode, number(page, 1000000))
                case ["remove", key]:
                    view = (
                        "Снять свободную ссылку с выдачи?",
                        ikb([btn("Да", f"r7:delete:{number(key, 2**63 - 1)}"), btn("Нет", "r7:stock:0")]),
                    )
                case ["delete", key]:
                    check(db.exec("DELETE FROM rs27_tokens WHERE id=? AND issued IS NULL", number(key, 2**63 - 1)).rowcount)
                    view = settings(app)
                case ["codes", page]:
                    view = campaigns(db, number(page, 1000000))
                case ["info", code]:
                    view = detail(app, code)
                case ["pause", code, flag] if flag in ("0", "1"):
                    db.exec("UPDATE rs27_promos SET paused=? WHERE code=?", int(flag), code)
                    view = detail(app, code)
                case ["gifts", page]:
                    view = gifts(db, uid, number(page, 1000000))
                case ["take", key]:
                    wid = number(key, 2**63 - 1)
                    url = service.claim(db, uid, wid)
                    view = (
                        f"🎁 Подарок №{wid} · ссылка сохранена в истории. Откройте её для получения.",
                        ikb([url_btn("Открыть подарок", url)], [btn("Мои подарки", "r7:gifts:0")]),
                    )
                case ["box", scope, page]:
                    view = tickets.inbox(app, uid, scope, number(page, 1000000), HOME)
                case ["thread", scope, key, page]:
                    view = tickets.thread(app, uid, scope, number(key, 2**63 - 1), number(page, 1000000))
                case ["reply", scope, key]:
                    tid = number(key, 2**63 - 1)
                    if tid:
                        check(not tickets.access(app, uid, scope, tid)["closed"], "Обращение закрыто.")
                    else:
                        check(scope == "mine")
                    await state.set_state(RefStarsCampaignInput.input)
                    await state.set_data({"r7": "reply", "tid": tid, "scope": scope})
                    view = (
                        "💬 Отправьте текст до 1500 символов или одно фото с подписью. "
                        "Не отправляйте пароли и коды входа.\n/cancel — отмена",
                        ikb([btn("В меню", HOME)]),
                    )
                case ["close" | "reopen" as op, scope, key]:
                    tid = number(key, 2**63 - 1)
                    tickets.change(app, uid, scope, tid, int(op == "close"))
                    await cb.answer()
                    await tickets.notify(app, cb.bot, uid, scope, tid, "закрыто" if op == "close" else "снова открыто")
                    return await show(cb, *tickets.thread(app, uid, scope, tid, 0))
                case ["photo", scope, key, mid]:
                    await tickets.photo(app, cb, scope, number(key, 2**63 - 1), number(mid, 2**63 - 1))
                    return await cb.answer()
                case _:
                    raise ValueError("Кнопка устарела.")
        except ValueError as exc:
            return await cb.answer(str(exc)[:180], show_alert=True)
        await cb.answer()
        await show(cb, *view)

    return rt
