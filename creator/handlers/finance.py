"""Private admin reconciliation UI. Cash attestations never initiate a money movement."""
from __future__ import annotations

import secrets
import sqlite3
import time
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator.boostly_rewards import summary as boostly_summary
from creator.finance_center import (
    CASH_CATEGORIES,
    CASH_IN,
    CASH_OUT,
    MIN_MONTH,
    StaleRevision,
    activity_report,
    cash_history,
    cash_report,
    current_month,
    mgram_child_count,
    month_bounds,
    parse_amount,
    save_cash_entry,
    shift_month,
    usd_minor,
)
from creator.finance_evidence import compare_month
from creator.finance_obligations import obligations
from creator.handlers.access import private_admin
from creator.handlers.admin import IsAdmin
from creator.keyboards import btn, ikb
from creator.money import rub
from creator.services import Ctx
from creator.states import Admin
from creator.ui import screen, show

router = Router(name="finance_center")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())
MONTH = r"[0-9]{4}-(?:0[1-9]|1[0-2])"
CASH_STATES = {Admin.cash_input.state, Admin.cash_confirm.state}
CONFIRM_TTL = 900


def _value(amount: int | None) -> str:
    return "нет данных" if amount is None else rub(amount)


def _can_edit(event, ctx: Ctx) -> bool:
    return private_admin(event, ctx) and event.from_user.id == ctx.cfg.approver


def _valid_month(month: str) -> bool:
    try:
        month_bounds(month)
        return True
    except ValueError:
        return False


def _month_nav(prefix: str, month: str) -> list:
    row = []
    if month > MIN_MONTH:
        row.append(btn("◀️ Месяц", f"{prefix}:{shift_month(month, -1)}"))
    if month < current_month():
        row.append(btn("Месяц ▶️", f"{prefix}:{shift_month(month, 1)}"))
    return row


def _cash_view(ctx: Ctx, month: str, editable: bool):
    report = cash_report(ctx.db, month)
    lines = ["<b>Поступления по выпискам</b>"]
    lines += [f"{label}: {_value(report.entries[key].amount)}" for key, label in CASH_IN.items()]
    lines += ["", "<b>Фактические расходы</b>"]
    lines += [f"{label}: {_value(report.entries[key].amount)}" for key, label in CASH_OUT.items()]
    total = (f"Чистый денежный поток периода: <b>{rub(report.net)}</b>" if report.net is not None
             else "Чистый денежный поток не рассчитан: есть незаполненные статьи.")
    coverage = len(CASH_CATEGORIES) - len(report.missing)
    text = screen("💰 Сверка поступлений и расходов", f"Месяц: {month} (UTC)",
                  f"Заполнено: {coverage}/{len(CASH_CATEGORIES)} · ручная сверка",
                  f"Учтено поступлений: {rub(report.known_in)} · расходов: {rub(report.known_out)}", total,
                  details_lines=lines)
    text += ("\n\n<i>Только деньги креатора, по выпискам. Не баланс сети, не прибыль и не доступный остаток. "
             "Пополнения клиентов могут быть обязательствами. Пустая статья не равна нулю. "
             "Текущий месяц предварительный.</i>")
    rows = [_month_nav("a:cash", month), [btn("📊 Начисления сетей", f"a:netfin:{month}")],
            [btn("🧾 Сравнить с выписками", f"a:evidence:{month}")]]
    if editable:
        rows.append([btn("✏️ Внести / исправить данные", f"a:cash:fields:{month}", ButtonStyle.PRIMARY)])
    else:
        text += "\nИзменять сверку может только назначенный согласующий выводы."
    rows += [[btn("📜 История сверки", f"a:cash:history:{month}:0")], [btn("⬅️ Финансы", "a:g:fin")]]
    return text, ikb(*rows)


async def _show_cash(cb: CallbackQuery, ctx: Ctx, month: str) -> None:
    text, kb = _cash_view(ctx, month, _can_edit(cb, ctx))
    await show(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "a:cash")
@router.callback_query(F.data.regexp(rf"^a:cash:{MONTH}$"))
async def cash_home(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    month = current_month() if cb.data == "a:cash" else cb.data.rsplit(":", 1)[1]
    if not _valid_month(month):
        await cb.answer("Некорректный период", show_alert=True)
        return
    if await state.get_state() in CASH_STATES:
        await state.clear()  # navigating back discards a pending edit
    await _show_cash(cb, ctx, month)


@router.callback_query(F.data.regexp(rf"^a:cash:fields:{MONTH}$"))
async def cash_fields(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    month = cb.data.rsplit(":", 1)[1]
    if not _can_edit(cb, ctx) or not _valid_month(month):
        await cb.answer("Недоступно", show_alert=True)
        return
    active = await state.get_state()
    if active is not None and active not in CASH_STATES:
        await cb.answer("Завершите текущую настройку или /cancel.", show_alert=True)
        return
    if active in CASH_STATES:
        await state.clear()
    report = cash_report(ctx.db, month)
    rows = []
    for group in (CASH_IN, CASH_OUT):
        buttons = [btn(("✅ " if report.entries[k].amount is not None else "▫️ ") + label,
                       f"a:cash:edit:{month}:{k}") for k, label in group.items()]
        rows.extend(buttons[i:i + 2] for i in range(0, len(buttons), 2))
    rows.append([btn("⬅️ Сверка", f"a:cash:{month}")])
    text = screen("✏️ Статьи денежного потока", month, "Выберите одну статью для внесения или исправления.",
                  "Указывайте итоги за весь месяц, а не очередную отдельную выплату. Новое значение заменяет итог статьи.")
    await show(cb, text, ikb(*rows))
    await cb.answer()


GUIDANCE = {
    "tgrass": "Только фактические поступления от TGrass на сторону креатора, после удержанных комиссий.",
    "piarflow": "Только фактические поступления от PiarFlow на сторону креатора, после удержанных комиссий.",
    "mgram": "Только поступления MGRAM креатору; не доходы сторонних владельцев в их аккаунтах.",
    "boostly": "Только полученные выплаты Boostly; не task.paid и не баланс внутри сети.",
    "client": "Фактически полученные платежи клиентов, включая пополнения; не внутренние переводы баланса.",
    "other_in": "Другие поступления креатора, не учтённые в остальных статьях.",
    "payouts": "Реально перечисленные выплаты владельцам из средств креатора; не ожидающие заявки.",
    "refunds": "Фактически возвращённые клиентам деньги; не возвраты на внутренний баланс.",
    "operations": "Фактически оплаченные серверы, сервисы, налоги и комиссии, не удержанные из поступлений.",
    "other_out": "Другие фактические расходы, не учтённые в остальных статьях.",
}


@router.callback_query(F.data.regexp(rf"^a:cash:edit:{MONTH}:[a-z_]+$"))
async def cash_edit(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    _, _, _, month, category = cb.data.split(":")
    if not _can_edit(cb, ctx) or not _valid_month(month) or category not in CASH_CATEGORIES:
        await cb.answer("Недоступно", show_alert=True)
        return
    active = await state.get_state()
    if active is not None and active not in CASH_STATES:
        await cb.answer("Завершите текущую настройку или /cancel.", show_alert=True)
        return
    entry = cash_report(ctx.db, month).entries[category]
    await state.set_data({"month": month, "category": category, "revision": entry.revision,
                          "previous": entry.amount, "started": int(time.time())})
    await state.set_state(Admin.cash_input)
    text = screen(f"✏️ {CASH_CATEGORIES[category]}", f"Месяц: {month} (UTC)",
                  f"Сейчас: {_value(entry.amount)}", GUIDANCE[category],
                  "Введите общий итог в ₽: 1234,56. 0 — подтверждённый ноль; - — нет данных.",
                  "Иностранная валюта: только фактически подтверждённый рублёвый эквивалент. Не вводите ключи и реквизиты.")
    await show(cb, text, ikb([btn("❌ Отмена", f"a:cash:fields:{month}")]))
    await cb.answer()


def _draft_valid(data: dict) -> bool:
    month, category = data.get("month"), data.get("category")
    return (isinstance(month, str) and _valid_month(month) and isinstance(category, str)
            and category in CASH_CATEGORIES and type(data.get("revision")) is int and data["revision"] >= 0
            and "previous" in data and (data["previous"] is None or type(data["previous"]) is int)
            and type(data.get("started")) is int and 0 <= time.time() - data["started"] <= CONFIRM_TTL)


@router.message(Admin.cash_input, F.text)
async def cash_input(message: Message, state: FSMContext, ctx: Ctx) -> None:
    data = await state.get_data()
    if not _can_edit(message, ctx) or not _draft_valid(data):
        await state.clear()
        await message.answer("Сверка недоступна или срок ввода истёк. Откройте раздел заново.")
        return
    try:
        amount = parse_amount(message.text)
    except ValueError:
        await message.answer("Введите неотрицательную сумму в ₽ с точностью до копейки или - (нет данных).")
        return
    nonce = secrets.token_hex(8)
    if await state.get_data() != data or await state.get_state() != Admin.cash_input.state:
        await message.answer("Сверка уже изменена. Откройте статью заново.")
        return
    await state.set_data({**data, "amount": amount, "nonce": nonce})
    await state.set_state(Admin.cash_confirm)
    text = screen("Проверьте итог по выписке", f"{data['month']} · {CASH_CATEGORIES[data['category']]}",
                  f"Было: {_value(data['previous'])}", f"Станет: <b>{_value(amount)}</b>",
                  "Подтверждаю сверку за этот месяц. Запись не пополняет баланс и не отправляет деньги.")
    await show(message, text, ikb([btn("✅ Подтверждаю", f"a:cash:confirm:{nonce}", ButtonStyle.SUCCESS)],
                                  [btn("❌ Отмена", f"a:cash:fields:{data['month']}")]))


@router.callback_query(F.data.regexp(r"^a:cash:confirm:[0-9a-f]{16}$"))
async def cash_confirm(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not _can_edit(cb, ctx):
        await cb.answer("Недоступно", show_alert=True)
        return
    data = await state.get_data()
    if (await state.get_state() != Admin.cash_confirm.state or not _draft_valid(data)
            or data.get("nonce") != cb.data.rsplit(":", 1)[1] or "amount" not in data):
        await cb.answer("Подтверждение устарело. Откройте сверку заново.", show_alert=True)
        return
    # Re-check the current financial role after awaiting FSM data.
    if not _can_edit(cb, ctx):
        await cb.answer("Недоступно", show_alert=True)
        return
    try:
        save_cash_entry(ctx.db, data["month"], data["category"], data["amount"], admin_id=cb.from_user.id,
                        expected_revision=data["revision"])
    except StaleRevision:
        await state.clear()
        await cb.answer("Другой администратор уже изменил статью. Откройте свежие данные.", show_alert=True)
        return
    except (ValueError, sqlite3.Error):
        await cb.answer("Не удалось записать сверку. Балансы не изменены.", show_alert=True)
        return
    await state.clear()
    await _show_cash(cb, ctx, data["month"])


@router.callback_query(F.data.regexp(rf"^a:cash:history:{MONTH}:[0-9]{{1,9}}$"))
async def history(cb: CallbackQuery, ctx: Ctx) -> None:
    _, _, _, month, page_s = cb.data.split(":")
    if not _valid_month(month):
        await cb.answer("Некорректный период", show_alert=True)
        return
    entries, page, pages = cash_history(ctx.db, month, int(page_s))
    lines = []
    for entry in entries:
        stamp = datetime.fromtimestamp(entry["created_at"], timezone.utc).strftime("%d.%m %H:%M UTC")
        label = CASH_CATEGORIES.get(entry["category"], "Неизвестная статья")
        lines += [f"#{entry['id']} · {label} · {stamp}",
                  f"{_value(entry['old_amount'])} → {_value(entry['amount_kop'])} · админ {entry['admin_id']}", ""]
    text = screen("📜 История сверки", f"{month} · {page + 1}/{pages}",
                  details_lines=lines or ["Записей пока нет."])
    nav = []
    if page:
        nav.append(btn("◀️", f"a:cash:history:{month}:{page - 1}"))
    if page + 1 < pages:
        nav.append(btn("▶️", f"a:cash:history:{month}:{page + 1}"))
    await show(cb, text, ikb(nav, [btn("⬅️ Сверка", f"a:cash:{month}")]))
    await cb.answer()


@router.callback_query(F.data == "a:netfin")
@router.callback_query(F.data.regexp(rf"^a:netfin:{MONTH}$"))
@router.callback_query(F.data.regexp(rf"^a:netfin:{MONTH}:[1-9][0-9]{{0,17}}$"))
async def network_finance(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    month = current_month() if len(parts) == 2 else parts[2]
    bot_id = int(parts[3]) if len(parts) == 4 else None
    if not _valid_month(month) or (bot_id is not None and ctx.db.bot(bot_id) is None):
        await cb.answer("Бот или период недоступен", show_alert=True)
        return
    report = activity_report(ctx.db, month, bot_id=bot_id)
    lines = []
    for item in report.networks:
        lines += [f"<b>{item.name}</b> · {item.count} операций",
                  f"Начислено: {rub(item.credited)} · штрафы: {rub(item.penalties)} ({item.penalty_count})",
                  f"Разность записей: {rub(item.net)}", ""]
    lines += [f"Boostly: наблюдалось paid, без отмен/споров: {usd_minor(report.boostly_paid_minor)} "
              f"({report.boostly_paid_count})",
              f"Отмены / споры с paid: {usd_minor(report.boostly_review_minor)} ({report.boostly_review_count})",
              f"MGRAM: записей регистрации на сейчас — {report.mgram_registrations}"]
    if bot_id is None:
        held = boostly_summary(ctx.db)
        lines += [f"Boostly на сейчас: ожидание {rub(held.awaiting_payment_kop)}, удержано {rub(held.paid_held_kop)}",
                  f"Спорных записей Boostly: {held.review}",
                  "MGRAM: локальные награды см. в карточке бота; единого учёта наград в ₽ нет."]
    else:
        n = mgram_child_count(ctx.sup.bot_dir(bot_id) / "bot.db", month)
        lines.append(f"MGRAM: зачтено в дочерней БД — {'нет данных' if n is None else n} заданий.")
    scope = "Все боты, включая историю удалённых" if bot_id is None else f"Бот ID {bot_id}, все исторические владельцы"
    text = screen("📊 Сверка начислений сетей", f"{month} (UTC) · {scope}", details_lines=lines, expandable=True)
    text += ("\n\n<i>Локальные записи: даты операций и штрафов, не даты фактических выплат. "
             "Boostly paid — запись о зачислении внутри сети, не поступление денег. USD не суммируется с ₽. "
             "MGRAM: внутренние награды не являются рублёвым доходом креатора. Отписки и споры могут изменить картину.</i>")
    nav = _month_nav("a:netfin", month)
    if bot_id is not None:
        # Preserve scope when navigating across months.
        nav = [btn(b.text, f"{b.callback_data}:{bot_id}") for b in nav]
    rows = [nav, [btn("💰 Сверка по выпискам", f"a:cash:{month}")],
            [btn("🔎 Сверка Boostly", "a:blreview:0")]]
    rows.append([btn("⬅️ Бот", f"a:bot:{bot_id}")] if bot_id is not None
                else [btn("⬅️ Монетизация", "a:monetization:30")])
    await show(cb, text, ikb(*rows))
    await cb.answer()


@router.callback_query(F.data == "a:obligations")
async def obligations_view(cb: CallbackQuery, ctx: Ctx) -> None:
    report = obligations(ctx.db)
    lines = [
        f"Резерв рекламной биржи · {rub(report.exchange_reserve_kop)}",
        f"Положительные балансы: {rub(report.user_balance_kop)} ({report.positive_users} чел.)",
        f"Резерв заявок: {rub(report.pending_gross_kop)} ({report.pending_withdrawals} шт.)",
        f"К выплате по этим заявкам: {rub(report.pending_net_kop)} (не прибавлять к резерву)",
        f"Отрицательные балансы: {rub(report.user_negative_kop)} ({report.negative_users} чел.; не вычитаются)",
        f"Остатки хостинга: {rub(report.hosting_kop)} ({report.hosting_bots} действующих ботов)",
        "",
        "<b>Отдельные показатели, не входят в ориентир резерва</b>",
        f"Boostly: ожидают оплаты {rub(report.boostly_waiting_kop)} · удержано {rub(report.boostly_held_kop)}",
        f"Споры Boostly: {report.boostly_review_count} (возможны уже начисленные суммы)",
        f"LavePay: принятые, ещё не обработанные события: {report.received_jobs}; "
        f"из корректно связанных счетов: {rub(report.received_known_kop)}",
    ]
    text = screen("🛡 Обязательства и контроль", "Состояние локальной БД на сейчас",
                  f"Ориентир резерва балансов и заявок: <b>{rub(report.balance_reserve_indicator)}</b>",
                  f"Заявки от 72 ч: {report.delayed_withdrawals} · платежи от 1 ч: {report.delayed_payments}",
                  f"Несогласованные состояния платежных заданий: {report.payment_inconsistencies}",
                  details_lines=lines, expandable=True)
    text += ("\n\n<i>Ориентир не равен бухгалтерскому долгу, доступным средствам или прибыли. "
             "Балансы включают невыводимые пополнения. Хостинг, условные награды и средства дочерних ботов отдельно. "
             "Покрытие реальными деньгами не проверяется. Пороги — диагностические, без изменения правил вывода.</i>")
    rows = [[btn("🔄 Обновить", "a:obligations")],
            [btn("💳 LavePay", "a:lave:0"), btn("🔎 Boostly", "a:blreview:0")]]
    if _can_edit(cb, ctx):
        rows.append([btn("💸 Заявки на вывод", "a:wd:0")])
    rows += [[btn("🧾 Сравнить с выписками", "a:evidence")], [btn("⬅️ Финансы", "a:g:fin")]]
    await show(cb, text, ikb(*rows))
    await cb.answer()


@router.callback_query(F.data == "a:evidence")
@router.callback_query(F.data.regexp(rf"^a:evidence:{MONTH}$"))
async def evidence_view(cb: CallbackQuery, ctx: Ctx) -> None:
    month = current_month() if cb.data == "a:evidence" else cb.data.rsplit(":", 1)[1]
    if not _valid_month(month):
        await cb.answer("Некорректный период", show_alert=True)
        return
    report = compare_month(ctx.db, month)
    lines = []
    for item in report:
        imported = rub(item.imported_kop) if item.active_count else "нет активных записей"
        difference = item.difference
        delta = "—" if difference is None else (f"+{rub(difference)}" if difference > 0 else rub(difference))
        lines += [f"<b>{CASH_CATEGORIES[item.category]}</b>",
                  f"Вручную: {_value(item.manual_kop)} · по импорту: {imported}",
                  f"Разница: {delta} · операций: {item.active_count} · аннулировано: {item.voided_count}", ""]
    compared = sum(item.difference is not None for item in report)
    discrepancies = sum(item.difference is not None and item.difference != 0 for item in report)
    text = screen("🧾 Сравнение с выписками", f"{month} (UTC)",
                  f"Активных операций: {sum(item.active_count for item in report)} · "
                  f"сопоставлено статей: {compared}/{len(CASH_CATEGORIES)}",
                  f"Расхождения в сопоставленных статьях: {discrepancies}", details_lines=lines, expandable=True)
    text += ("\n\n<i>Импорт: подготовленный CSV через сервер. Разница = импорт минус ручной итог. "
             "Даже совпадение не доказывает полноту выписок. Отсутствие записей — не подтверждённый ноль. "
             "Исправления могут менять прошлые месяцы; пользовательские балансы не затрагиваются.</i>")
    await show(cb, text, ikb(_month_nav("a:evidence", month),
                            [btn("🔄 Обновить", f"a:evidence:{month}")],
                            [btn("💰 Сверка поступлений", f"a:cash:{month}"), btn("📜 Журнал", "a:alog:0:finance")],
                            [btn("⬅️ Финансы", "a:g:fin")]))
    await cb.answer()


@router.callback_query(F.data.startswith("a:evidence:"))
@router.callback_query(F.data.startswith("a:cash:"))
@router.callback_query(F.data.startswith("a:netfin:"))
async def invalid(cb: CallbackQuery) -> None:
    await cb.answer("Кнопка устарела", show_alert=True)
