"""RefStars operations. Withdrawal writes stay in the shared payout handlers."""

import secrets
import time

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from child.money import as_minor, fmt
from child.rs27 import check, money
from child.rs27_support import date
from child.ui import btn, grid, ikb, show
from child.withdrawals import STATUSES, format_amount, format_unit, is_owner, number
from child.workspace import plain, private_chat

MANUAL = """w.status='pending' AND NOT EXISTS
    (SELECT 1 FROM payout_jobs j WHERE j.withdrawal_id=w.id)"""
INTERVALS = (0, 15, 30, 60, 120, 180, 360, 720, 1440, 2880)
PANEL = "r8:panel"
BACK = "r8:queue:manual:0"
PERIODS = {"1": "24 часа", "7": "7 дней", "30": "30 дней", "0": "Всё время"}


def prepare(db):
    with db.tx():
        db.exec("CREATE INDEX IF NOT EXISTS rs28_fifo ON withdrawals(created_at,id) WHERE status='pending'")
        db.exec("CREATE INDEX IF NOT EXISTS rs28_person ON withdrawals(user_id,created_at,id)")
        db.exec("""CREATE TABLE IF NOT EXISTS rs28_changes(
             token TEXT PRIMARY KEY, actor INTEGER, uid INTEGER, delta INTEGER, previous INTEGER,
             currency TEXT, reason TEXT, created INTEGER)""")
        db.exec("CREATE INDEX IF NOT EXISTS rs28_audit ON rs28_changes(uid,created)")


def now():
    return int(time.time())


def duration(minutes):
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    return " ".join(f"{n} {unit}" for n, unit in [(days, "дн."), (hours, "ч"), (minutes, "мин")] if n) or "менее минуты"


def interval(db):
    value = db._meta("rs28:minutes")
    return int(value) if value in {str(n) for n in INTERVALS} else 0


def position(db, wid):
    return db.one(
        f"""SELECT count(*) AS total,
                  count(CASE WHEN (w.created_at,w.id)<=(s.created_at,s.id) THEN 1 END) AS place
                  FROM withdrawals s JOIN withdrawals w ON {MANUAL}
                  WHERE s.id=? AND s.status='pending'
                  AND NOT EXISTS(SELECT 1 FROM payout_jobs WHERE withdrawal_id=s.id)
                  HAVING count(*)>0""",
        wid,
    )


def queue_line(db, wid):
    row = position(db, wid)
    if not row:
        return ""
    n = row["place"]
    text = f"📍 Место в ручной очереди: <b>{n} из {row['total']}</b> · впереди {n - 1}"
    each = interval(db)
    if each:
        text += f"\n🕒 Примерное ожидание: {duration(n * each)} · по {duration(each)} на заявку"
    return text


def speed(db):
    each = interval(db)
    buttons = [btn(("✓ " if n == each else "") + (duration(n) if n else "Без оценки"), f"r8:set:{n}") for n in INTERVALS]
    return (
        "🕒 <b>Темп ручной очереди</b>\n\nВыберите среднее время на одну заявку. Бот умножит его "
        "на текущую позицию, включая саму заявку. Это ориентир с момента просмотра. "
        "Для выплат через провайдера прогноз не показывается.",
        ikb(*grid(buttons, 2), [btn("К очереди", BACK)]),
    )


def page_nav(prefix, page, more):
    row = []
    if page:
        row.append(btn("← Назад", f"{prefix}:{page - 1}"))
    if more:
        row.append(btn("Далее →", f"{prefix}:{page + 1}"))
    return [row] if row else []


def overview(app):
    db = app.db
    total, banned, blocked = db.one(
        "SELECT count(*),count(case when banned=1 then 1 end),count(case when blocked=1 then 1 end) FROM users"
    )
    manual, oldest = db.one(f"SELECT count(*),min(w.created_at) FROM withdrawals w WHERE {MANUAL}")
    pending = db.scalar("SELECT count(*) FROM withdrawals WHERE status='pending'")
    waiting = db.scalar("SELECT count(*) FROM rs27_tickets WHERE closed=0 AND waiting=1")
    stock = db.scalar("SELECT count(*) FROM rs27_tokens WHERE issued IS NULL")
    wins = db.scalar("SELECT count(*) FROM rs27_wins WHERE claimed IS NULL")
    age = duration(max(0, now() - oldest) // 60) if oldest is not None else "—"
    text = (
        f"🌟 <b>Управление RefStars</b>\n\nПользователи: {total} · бан: {banned} · заблокировали бота: {blocked}"
        f"\nРучные заявки: {manual} · у провайдера: {pending - manual}\nСамая ранняя ждёт: {age}"
        f"\nТикеты без ответа: {waiting}\nNFT · ожидают получения: {wins} · запас ссылок: {stock}"
    )
    return text, ikb(
        [btn("⏳ Очередь", BACK), btn("📊 Финансы", "r8:fin:7:0")],
        [btn("👥 Пользователи", "adm:users:0"), btn("🔎 Найти участника", "adm:usearch")],
        [btn("🧾 Найти заявку", "r8:find"), btn("📜 Журнал", "adm:olog:0")],
        [btn("🎁 Награды", "r7:settings"), btn("💬 Без ответа", "r7:box:wait:0")],
        [btn("🔄 Обновить", PANEL), btn("В админку", "adm:main")],
    )


def queue(db, mode, page):
    check(mode in ("manual", "jobs"))
    where = MANUAL if mode == "manual" else "w.status='pending' AND p.withdrawal_id IS NOT NULL"
    rows = db.all(
        f"""SELECT w.*,p.status AS job FROM withdrawals w LEFT JOIN payout_jobs p ON p.withdrawal_id=w.id
                WHERE {where} ORDER BY w.created_at,w.id LIMIT 7 OFFSET ?""",
        page * 6,
    )
    title = "Ручная очередь" if mode == "manual" else "Заявки провайдера"
    lines = [f"⏳ <b>{title}</b> · стр. {page + 1}"]
    kb = [[btn("Ручные", BACK), btn("Провайдер", "r8:queue:jobs:0")]]
    for i, w in enumerate(rows[:6], 1 + page * 6):
        label = (
            f"Место {i}"
            if mode == "manual"
            else {"queued": "В очереди", "submitted": "Отправлено", "awaiting_approval": "На согласовании"}.get(
                w["job"], "Проверить статус"
            )
        )
        if mode != "manual":
            from child import rs29
            if w["method"] in rs29.METHODS:
                label = rs29.STATUS.get(w["job"], "Проверить статус")
        age = duration(max(0, now() - w["created_at"]) // 60)
        lines.append(f"{label} · №{w['id']} · {format_amount(w)}\nID {w['user_id']} · прошло {age}")
        kb.append([btn(f"№{w['id']} · {label}", f"wh:detail:pending:0:{w['id']}")])
    if not rows:
        lines.append("Здесь нет заявок.")
    kb.extend(page_nav("r8:queue:" + mode, page, len(rows) > 6))
    if mode == "manual":
        kb.append([btn("🕒 Настроить ожидание", "r8:speed")])
    kb.extend(
        [
            [btn("Архив", "wh:list:completed:0"), btn("Поиск по №", "r8:find")],
            [btn("Обновить", f"r8:queue:{mode}:{page}"), btn("Управление", PANEL)],
        ]
    )
    return "\n\n".join(lines), ikb(*kb)


def finance(app, period, page):
    # A consistent local snapshot without blocking other WAL writers.
    db = app.db
    with db.lock:
        if db.conn.in_transaction:
            return finance_view(app, period, page)
        db.conn.execute("BEGIN")
        try:
            return finance_view(app, period, page)
        finally:
            db.conn.rollback()


def finance_view(app, period, page):
    check(period in PERIODS)
    db = app.db
    unit = plain(app.currency, 40)
    since = now() - int(period) * 86400 if period != "0" else 0
    # Current balances and open obligations are snapshots, independent of the period.
    available = db.scalar("SELECT coalesce(sum(balance),0) FROM users")
    checks = db.scalar("SELECT coalesce(sum(amount*remaining),0) FROM gift_checks WHERE cancelled IS NULL")
    lines = [
        f"📊 <b>Финансы · {PERIODS[period]}</b>",
        f"Сейчас на балансах: {fmt(available)} {unit}\nВ открытых чеках: {fmt(checks)} {unit}",
        "Заявки по валюте при подаче. В ожидании — все открытые. Завершённые — по дате решения.",
    ]
    records = db.all(
        """SELECT * FROM (
               SELECT status,currency_at_request,count(*) AS n,sum(amount) AS total,0 AS debit,0 AS adjustment
               FROM withdrawals WHERE status='pending' OR ?=0 OR resolved_at>=?
               GROUP BY status,currency_at_request
               UNION ALL
               SELECT 'manual',currency,count(*),sum(max(delta,0)),sum(max(-delta,0)),1
               FROM rs28_changes WHERE created>=? GROUP BY currency
           ) ORDER BY adjustment,status!='pending',status,currency_at_request LIMIT 9 OFFSET ?""",
        since,
        since,
        since,
        page * 8,
    )
    for r in records[:8]:
        if r["adjustment"]:
            lines.append(f"Ручные изменения · +{fmt(r['total'])} / −{fmt(r['debit'])} {format_unit(r['currency_at_request'])}")
            continue
        label = STATUSES.get(r["status"], "Другие")
        lines.append(f"{label} · {r['n']} · {fmt(r['total'])} {format_unit(r['currency_at_request'])}")
    if not records:
        lines.append("Заявок и корректировок за период нет.")
    bonuses = db.scalar("SELECT coalesce(sum(amount),0) FROM rs27_start WHERE paid>=?", since)
    xtr, returned = db.one(
        """SELECT coalesce(sum(price),0),coalesce(sum(CASE WHEN refunded=1 THEN price ELSE 0 END),0)
                       FROM rp_orders WHERE paid>=? AND charge IS NOT NULL""",
        since,
    )
    lines.append(
        f"Стартовые награды в единицах бота: {fmt(bonuses)}\nБусты по дате покупки: {xtr} XTR · из них возвращено {returned} XTR"
    )
    if since:
        lines.append("Решения без даты видны только за всё время.")
    lines.append("Ручная отметка выплаты не подтверждает перевод. Суммы заявок и чеков уже вычтены из балансов.")
    buttons = [btn(("✓ " if p == period else "") + title, f"r8:fin:{p}:0") for p, title in PERIODS.items()]
    return "\n\n".join(lines), ikb(
        *grid(buttons, 2),
        *page_nav("r8:fin:" + period, page, len(records) > 8),
        [btn("Обновить", f"r8:fin:{period}:{page}"), btn("Управление", PANEL)],
    )


def person(app, uid):
    db = app.db
    u = db.user(uid)
    check(u, "Участник не найден.")
    friends, pending = db.one(
        """SELECT count(case when ref_rewarded=1 then 1 end),count(case when ref_rewarded=0 then 1 end)
                             FROM users WHERE referrer_id=?""",
        uid,
    )
    codes = db.scalar("SELECT count(*) FROM rs_used WHERE uid=?", uid)
    wins = db.scalar("SELECT count(*) FROM rs27_wins WHERE uid=?", uid)
    active = db.scalar("SELECT id FROM rs27_tickets WHERE uid=? AND closed=0", uid)
    queue_count = db.scalar("SELECT count(*) FROM withdrawals WHERE user_id=? AND status='pending'", uid)
    text = (
        f"👤 <b>{plain(u['full_name'] or 'Участник')}</b> · <code>{uid}</code>\n"
        f"Баланс: {fmt(u['balance'])} {plain(app.currency, 40)} · {'бан' if u['banned'] else 'доступ разрешён'}"
        f"\nПригласил: {u['referrer_id'] or '—'}\nДрузья: {friends} · на проверке: {pending}"
        f"\nПромокодов: {codes} · заработано NFT: {wins}\nОткрытых заявок: {queue_count}"
    )
    rows = [
        [btn("➕ Начислить", f"r8:add:{uid}"), btn("➖ Списать", f"r8:sub:{uid}")],
        [btn("Заявки", f"r8:history:{uid}:0"), btn("Корректировки", f"r8:changes:{uid}:0")],
        [btn("Друзья", f"r8:friends:{uid}:0"), btn("Карточка и бан", f"adm:u:{uid}")],
    ]
    if active:
        rows.append([btn("Открытый тикет", f"r7:thread:open:{active}:0")])
    if u["referrer_id"]:
        rows.append([btn("К пригласившему", f"r8:user:{u['referrer_id']}")])
    return text, ikb(*rows, [btn("Управление", PANEL)])


def history(db, kind, uid, page):
    prefix = f"r8:{kind}:{uid}"
    sql = {
        "history": "SELECT * FROM withdrawals WHERE user_id=? ORDER BY created_at DESC,id DESC",
        "friends": "SELECT * FROM users WHERE referrer_id=? ORDER BY created_at DESC,id DESC",
        "changes": "SELECT * FROM rs28_changes WHERE uid=? ORDER BY created DESC,rowid DESC",
    }[kind]
    items = db.all(sql + " LIMIT 6 OFFSET ?", uid, page * 5)
    lines = [f"<b>{dict(history='Заявки', friends='Друзья', changes='Ручные изменения')[kind]}</b> · ID {uid} · UTC"]
    rows = []
    for r in items[:5]:
        if kind == "history":
            scope = "pending" if r["status"] == "pending" else "completed"
            lines.append(f"№{r['id']} · {format_amount(r)} · {STATUSES.get(r['status'], 'Прочее')}")
            rows.append([btn(f"Заявка №{r['id']}", f"wh:detail:{scope}:0:{r['id']}")])
        elif kind == "friends":
            label = "Подтверждён" if r["ref_rewarded"] else "Ожидает"
            rows.append([btn(f"{r['id']} · {label}", f"r8:user:{r['id']}")])
        else:
            lines.append(
                f"{date(r['created'])} · владелец {r['actor']}\n{fmt(r['previous'])} → "
                f"{fmt(r['previous'] + r['delta'])} {format_unit(r['currency'])}\n{plain(r['reason'], 120)}"
            )
    if not items:
        lines.append("Записей пока нет.")
    rows.extend(page_nav(prefix, page, len(items) > 5))
    return "\n\n".join(lines), ikb(*rows, [btn("К участнику", f"r8:user:{uid}")])


class RefStarsOperations(StatesGroup):
    lookup = State()
    amount = State()
    confirm = State()


def apply_change(app, actor, data, token):
    db = app.db
    with db.tx():
        check(is_owner(app, actor) and data["actor"] == actor and data["token"] == token, "Подтверждение устарело.")
        check(now() <= data["until"] and app.currency == data["currency"], "Время или валюта изменились. Начните заново.")
        uid, delta = data["uid"], data["delta"]
        user = db.user(uid)
        check(user and user["balance"] == data["previous"], "Баланс изменился. Проверьте сумму заново.")
        check(delta and user["balance"] + delta >= 0, "Недостаточно средств.")
        check(
            db.exec(
                "INSERT OR IGNORE INTO rs28_changes VALUES(?,?,?,?,?,?,?,?)",
                token,
                actor,
                uid,
                delta,
                user["balance"],
                app.currency,
                data["reason"],
                now(),
            ).rowcount,
            "Операция уже выполнена.",
        )
        result = db.add_balance(uid, delta)
        db.log_owner(actor, "balance", str(uid), f"{fmt(delta)} {app.currency} · {data['reason']}")
        return result


def private(msg, uid):
    return isinstance(msg, Message) and private_chat(msg.chat.type, msg.chat.id, uid)


def router(app):
    rt, db = Router(name="rs28"), app.db

    @rt.message(Command("queue"), StateFilter(None))
    async def mine(msg: Message):
        uid = msg.from_user.id
        if not private(msg, uid):
            return
        w = db.one("SELECT id FROM withdrawals WHERE status='pending' AND user_id=? ORDER BY created_at,id LIMIT 1", uid)
        lines = ["⏳ <b>Мои заявки</b>"]
        rows = []
        if w:
            lines.append(queue_line(db, w["id"]) or "Заявка у провайдера. Подробности в карточке.")
            rows.append([btn(f"Заявка №{w['id']}", f"wh:detail:mine:0:{w['id']}")])
        else:
            lines.append("Открытых заявок нет.")
        await show(msg, "\n\n".join(lines), ikb(*rows, [btn("Все заявки", "wh:list:mine:0")]))

    @rt.message(StateFilter(RefStarsOperations.lookup, RefStarsOperations.amount), F.text)
    async def receive(msg: Message, state: FSMContext):
        uid = msg.from_user.id
        if not private(msg, uid) or not is_owner(app, uid):
            return
        mode = await state.get_state()
        data = await state.get_data()
        if not is_owner(app, uid):
            return
        try:
            if mode == RefStarsOperations.lookup.state:
                wid = number(msg.text.strip().lstrip("№#").strip())
                w = db.withdrawal(wid)
                check(w, "Заявка не найдена.")
                scope = "pending" if w["status"] == "pending" else "completed"
                await state.clear()
                if not is_owner(app, uid):
                    return
                return await show(
                    msg,
                    f"Заявка №{wid} · {format_amount(w)} · {STATUSES.get(w['status'], 'Прочее')}",
                    ikb([btn("Открыть заявку", f"wh:detail:{scope}:0:{wid}")], [btn("Управление", PANEL)]),
                )
            fields = msg.text.strip().split(maxsplit=1)
            check(len(fields) == 2 and len(fields[1]) <= 120, "Укажите сумму и причину до 120 символов.")
            delta = money(fields[0]) * data["sign"]
            target = data["uid"]
            user = db.user(target)
            check(user and delta, "Введите ненулевую сумму.")
            prev = as_minor(user["balance"])
            after = as_minor(prev + delta)
            check(after >= 0, "Недостаточно средств.")
            token = secrets.token_hex(12)
            await state.update_data(
                actor=uid, delta=delta, reason=fields[1], token=token, previous=prev, until=now() + 300, currency=app.currency
            )
            await state.set_state(RefStarsOperations.confirm)
            if not is_owner(app, uid):
                return
            return await show(
                msg,
                f"<b>Подтвердите изменение</b> · ID {target}\n"
                f"{fmt(prev)} → {fmt(after)} {plain(app.currency, 40)}\n"
                f"Изменение: {fmt(delta)} · {plain(fields[1], 120)}\n"
                "Причина будет видна пользователю. Подтверждение действует 5 минут.",
                ikb([btn("Подтвердить", "r8:yes:" + token), btn("Отмена", "r8:cancel")]),
            )
        except ValueError as exc:
            await msg.answer(plain(str(exc) or "Проверьте номер заявки.") + "\n/cancel — отмена")

    @rt.callback_query(F.data.startswith("r8:"))
    async def action(cb: CallbackQuery, state: FSMContext):
        uid, parts = cb.from_user.id, cb.data.split(":")[1:]
        mode = await state.get_state()
        data = await state.get_data() if mode else {}
        try:
            check(private(cb.message, uid) and is_owner(app, uid), "Только владелец в личном чате.")
            if parts == ["cancel"] and mode in (
                RefStarsOperations.lookup.state,
                RefStarsOperations.amount.state,
                RefStarsOperations.confirm.state,
            ):
                await state.clear()
                if not is_owner(app, uid):
                    return
                view = overview(app)
            elif parts[0] == "yes" and len(parts) == 2:
                check(mode == RefStarsOperations.confirm.state and data.get("token") == parts[1], "Подтверждение устарело.")
                result = apply_change(app, uid, data, parts[1])
                await state.clear()
                await cb.answer("Баланс изменён")
                from child.core import safe_send

                label = f"{fmt(data['delta'])} {plain(data['currency'], 40)}"
                ok = await safe_send(
                    cb.bot,
                    data["uid"],
                    f"Изменение баланса: {label}\nПричина: {plain(data['reason'], 120)}\nНовый баланс: {fmt(result)}",
                )
                if is_owner(app, uid):
                    text = f"✅ Баланс ID {data['uid']} изменён на {label}."
                    if not ok:
                        text += " Уведомление не доставлено."
                    await show(cb, text, ikb([btn("К участнику", f"r8:user:{data['uid']}")]))
                return
            else:
                check(not mode, "Завершите ввод или нажмите /cancel.")
                match parts:
                    case ["panel"]:
                        view = overview(app)
                    case ["queue", kind, p]:
                        view = queue(db, kind, number(p, page=True))
                    case ["speed"]:
                        view = speed(db)
                    case ["set", value] if value in {str(n) for n in INTERVALS}:
                        with db.tx():
                            db._set_meta("rs28:minutes", value)
                            db.log_owner(uid, "queue_minutes", detail=value)
                        view = speed(db)
                    case ["fin", period, p]:
                        view = finance(app, period, number(p, page=True))
                    case ["user", raw]:
                        view = person(app, number(raw))
                    case ["changes" | "history" | "friends" as kind, raw, p]:
                        view = history(db, kind, number(raw), number(p, page=True))
                    case ["find"]:
                        await state.set_state(RefStarsOperations.lookup)
                        view = "Введите номер заявки.", ikb([btn("Отмена", "r8:cancel")])
                    case ["add" | "sub" as kind, raw]:
                        target = number(raw)
                        check(db.user(target), "Участник не найден.")
                        await state.set_state(RefStarsOperations.amount)
                        await state.set_data({"uid": target, "sign": 1 if kind == "add" else -1})
                        label = "Начисление" if kind == "add" else "Списание"
                        view = (
                            f"{label} · ID {target}\nВведите сумму и причину. Пример — <code>1,50 Корректировка</code>",
                            ikb([btn("Отмена", "r8:cancel")]),
                        )
                    case _:
                        raise ValueError("Откройте раздел заново.")
        except ValueError as exc:
            return await cb.answer(str(exc)[:150] or "Проверьте параметры.", show_alert=True)
        await cb.answer()
        if is_owner(app, uid):
            await show(cb, *view)

    return rt
