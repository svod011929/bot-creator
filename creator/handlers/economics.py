"""Private admin economic reports and temporary, read-only scenario inputs."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator import autoplan
from creator import economics as ec
from creator.finance_center import CASH_IN, CASH_OUT, MAX_AMOUNT, MIN_MONTH, current_month, shift_month, usd_minor
from creator.handlers.access import private_admin
from creator.money import rub
from creator.services import Ctx
from creator.states import Economics
from creator.ui import btn, ikb, screen, show

router = Router(name="economics")
MONTH = re.compile(r"eco:(month|boostly):([0-9]{4}-(?:0[1-9]|1[0-2]))")
INPUT = re.compile(r"eco:input:(hosting|withdrawal|tgrass|piarflow|mgram|boostly)")
TTL = 900
DENIED = "Нет доступа"
UNAVAILABLE = "Расчёт временно недоступен. Попробуйте позже."
ACTIVE = "Завершите текущую настройку или нажмите /cancel."
HOST_FIELDS = "Ботов; дней; тариф ₽/сутки; переменные расходы ₽/бот/сутки; постоянные расходы за период ₽"
NET_FIELDS = "Заданий; поступление ₽/задание; награда ₽/задание; прочие расходы ₽/задание; резерв риска %"


def _money(amount: int | None) -> str:
    return "нет данных" if amount is None else rub(amount)


def _rate(ctx: Ctx, kind: str) -> int | None:
    key = {"hosting": "HOSTING_DAY_PRICE", "withdrawal": "WITHDRAW_FEE_PERCENT"}.get(kind, ec.RATE_KEYS.get(kind))
    if key is None:
        return None
    rate = ctx.price_or_none(key)
    maximum = 100 if kind == "withdrawal" else MAX_AMOUNT
    return rate if type(rate) is int and 0 <= rate <= maximum else None


def _month_nav(kind: str, month: str):
    row = []
    if month > MIN_MONTH:
        row.append(btn("◀️ Месяц", f"eco:{kind}:{shift_month(month, -1)}"))
    if month < current_month():
        row.append(btn("Месяц ▶️", f"eco:{kind}:{shift_month(month, 1)}"))
    return row


def _home_view(ctx: Ctx):
    month = shift_month(current_month(), -1)
    text = screen("🧮 Экономика креатора · 4B",
                  "Финансовый контроль и расчёт сценариев без изменения тарифов.",
                  f"Текущий тариф хостинга: {_money(_rate(ctx, 'hosting'))} / сутки",
                  details_lines=["Отчёт показывает внесённые поступления, выписки и локальные начисления раздельно.",
                                 "Калькуляторы используют ваши допущения. Они не меняют цены, выплаты и балансы."],
                  expandable=True)
    return text, ikb([btn("⚡ Авторасчёт · доходы и ставки","eco:auto","primary")],
                     [btn("📊 Отчёт по экономике", f"eco:month:{month}", "primary")],
                     [btn("🏠 Хостинг", "eco:input:hosting"), btn("💸 Комиссия вывода", "eco:input:withdrawal")],
                     [btn("📈 Сценарии рекламных ставок", "eco:net")],
                     [btn("📜 Архив Boostly", f"eco:boostly:{month}")],
                     [btn("⬅️ Финансы", "a:g:fin"), btn("📈 Монетизация", "a:g:integ")],
                     [btn("🏠 Админ-панель", "a:main")])


def _month_view(ctx: Ctx, month: str):
    evidence, activity = ec.network_month(ctx.db, month)
    entries = {item.category: item for item in evidence}
    complete = all(item.manual_kop is not None for item in evidence)
    missing = sum(item.manual_kop is None for item in evidence)
    summary = "Итог не рассчитан: нет данных по " + str(missing) + " статьям."
    if complete:
        receipts = sum(entries[key].manual_kop for key in CASH_IN)
        costs = sum(entries[key].manual_kop for key in CASH_OUT)
        summary = (f"По ручной сверке: поступления {rub(receipts)} · расходы {rub(costs)}\n"
                   f"Денежный поток: <b>{rub(receipts - costs)}</b>")
    lines = []
    activities = {item.name: item for item in activity.networks}
    for key, name in ec.NETWORK_NAMES.items():
        row = entries[key]
        imported = rub(row.imported_kop) if row.active_count else "нет активных записей"
        lines.append(f"<b>{name}</b> · поступления: {_money(row.manual_kop)} · импорт: {imported}")
        if row.difference is not None:
            lines.append(f"Разница импорт − отчёт: {rub(row.difference)}")
        if name in activities:
            item = activities[name]
            lines.append(f"Локально: {item.count} операций · начислено {rub(item.credited)} · "
                         f"корректировки {rub(item.penalties)} · нетто {rub(item.net)}")
        else:
            lines.append(f"Подключений рассылок сейчас: {activity.mgram_registrations}; денежные начисления неизвестны.")
    text = screen(f"📊 Экономика · {month} UTC", summary,
                  "Текущий месяц ещё не завершён." if month == current_month() else "Календарный месяц.",
                  f"Заполнено статей: {len(evidence) - missing}/{len(evidence)} · "
                  f"расхождений с импортом: {sum(item.difference not in (0, None) for item in evidence)}",
                  "Поступления и начисления относятся к разным контурам учёта.",
                  details_lines=lines + ["Импорт может быть неполным. Даже совпадение сумм не подтверждает полноту выписки.",
                                         "Начисления не вычитаются из поступлений: даты, валюты, расходы и обязательства "
                                         "могут различаться. Это не бухгалтерская прибыль."], expandable=True)
    return text, ikb(_month_nav("month", month), [btn("📜 Архив Boostly", f"eco:boostly:{month}")],
                     [btn("💰 Сверка", f"a:cash:{month}"), btn("🧾 Выписки", f"a:evidence:{month}")],
                     [btn("🛡 Обязательства", "a:obligations")], [btn("⬅️ Экономика", "eco:home"), btn("🏠 Панель", "a:main")])


def _boostly_view(ctx: Ctx, month: str):
    item = ec.boostly_cohort(ctx.db, month)
    if item.matched:
        totals = [f"Оплата внутри сети: {usd_minor(item.publisher_minor)}",
                  f"Начислено владельцам: {rub(item.owner_kop)}",
                  f"Минимальный курс для покрытия этих наград: {_money(item.minimum_fx_kop)} за 1 USD"]
    else:
        totals = ["Нет сопоставленных операций. Курс и результат не рассчитаны."]
    text = screen(f"🚀 Boostly · {month} UTC", f"Начислений: {item.total} · сопоставлено: {item.matched}",
                  f"Исключено из сопоставления: {item.excluded}", *totals,
                  details_lines=["Группа по месяцу локального начисления, с текущим статусом released. "
                                 "Одна запись задания должна совпадать с одной операцией начисления.",
                                 "Исключены старые, спорные, несогласованные и повторные операции.",
                                 "Курс — только математический порог покрытия наград; без комиссий, налогов и иных расходов. "
                                 "Оплата внутри сети не является банковским поступлением.",
                                 "Существующие правила удержаний, ставок и доступности вывода не изменены."], expandable=True)
    return text, ikb(_month_nav("boostly", month),
                     [btn("🔎 Сверка Boostly", "a:blreview:0"), btn("📊 К отчёту", f"eco:month:{month}")],
                     [btn("⬅️ Экономика", "eco:home"), btn("🏠 Панель", "a:main")])


def _network_view(ctx: Ctx):
    lines = [f"{name}: {_money(_rate(ctx, key))} / задание"
             for key, name in ec.NETWORK_NAMES.items() if key in ("tgrass", "piarflow")]
    text = screen("📈 Сценарии рекламных ставок", *lines, "MGRAM: нет единой ставки владельца в креаторе.",
                  details_lines=["Выберите сеть и введите предполагаемое поступление в рублях после комиссий сети "
                                 "и конвертации. Отдельно задайте награду, прочие расходы и резерв риска.",
                                 "Для MGRAM расчёт — произвольная модель, не расчёт существующих выплат."], expandable=True)
    return text, ikb([btn("TGrass", "eco:input:tgrass"), btn("PiarFlow", "eco:input:piarflow")],
                     [btn("MGRAM · рассылки", "eco:input:mgram"), btn("Boostly · архив", "eco:input:boostly")],
                     [btn("⬅️ Экономика", "eco:home"), btn("🏠 Панель", "a:main")])


def _prompt(ctx: Ctx, kind: str):
    current = _rate(ctx, kind)
    if kind == "withdrawal":
        title = "💸 Сценарий комиссии вывода"
        fields = "Сумма заявки ₽; комиссия %; внешние расходы на выплату ₽"
        example = "1000; 5; 30"
        note = "Сравнение с действующей комиссией, без заявки на вывод. Расходы задайте по условиям платёжной системы."
        previous = "eco:home"
    elif kind == "hosting":
        title = "🏠 Сценарий хостинга"
        fields = HOST_FIELDS
        example = "100; 30; 4,50; 0,50; 5000"
        note = "Считайте только оплачиваемые боты. Бесплатные дни, VIP, простой, налоги и комиссии учтите в расходах."
        previous = "eco:home"
    else:
        title = f"📈 Сценарий · {ec.NETWORK_NAMES[kind]}"
        fields = NET_FIELDS
        example = "1000; 1,20; 0,50; 0,10; 15"
        note = ("Поступление — предполагаемая сумма к получению за задание после комиссий сети и конвертации в ₽. "
                "Резерв 0–100% уменьшает её для учёта рисков, а не изменяет фактическую комиссию.")
        previous = "eco:net"
    rate_label = (f"{current}%" if current is not None else "нет данных") if kind == "withdrawal" else _money(current)
    number = "три значения" if kind == "withdrawal" else "пять значений"
    text = screen(title, f"Действующая ставка: {rate_label}", f"Введите {number} через точку с запятой:",
                  fields, f"Пример: <code>{example}</code>", details_lines=[note, "Только расчёт. Никаких изменений тарифа."],
                  expandable=True)
    return text, ikb([btn("⬅️ Отменить расчёт", previous)])


def _host_result(ctx: Ctx, plan: ec.HostingScenario):
    current = _rate(ctx, "hosting")
    breakeven = ("не достигается при такой ставке и затратах" if plan.break_even_bots is None else str(plan.break_even_bots))
    lines = [f"Ботов: {plan.bots} · дней: {plan.days} · тариф: {rub(plan.price)} / сутки",
             f"Выручка: {rub(plan.revenue)} · расходы: {rub(plan.costs)}",
             f"Расчётный результат: <b>{rub(plan.net)}</b>", f"Ботов для покрытия расходов: {breakeven}",
             f"Минимальный тариф при указанном числе ботов: {_money(plan.break_even_price)} / сутки"]
    if current is not None:
        baseline = plan.at_price(current)
        lines += [f"При действующем тарифе {rub(current)}: {rub(baseline.net)}",
                  f"Изменение результата: {rub(plan.net - baseline.net)}"]
    text = screen("🏠 Окупаемость хостинга · сценарий", *lines,
                  details_lines=[f"Переменные расходы: {rub(plan.variable_per_day)} / бот / сутки; "
                                 f"постоянные расходы: {rub(plan.fixed)}.",
                                 "Все боты в модели оплачивают все указанные дни. "
                                 "Спрос, скидки и расходы не меняются при сравнении. Это не прогноз поступлений.",
                                 "Тариф не изменён."], expandable=True)
    return text, ikb([btn("🧮 Новый расчёт", "eco:input:hosting", "primary")],
                     [btn("⚙️ Редактор тарифа", "a:price:HOSTING_DAY_PRICE")], [btn("⬅️ Экономика", "eco:home")])


def _network_result(ctx: Ctx, kind: str, plan: ec.NetworkScenario):
    current = _rate(ctx, kind)
    maximum = "нет безубыточной ставки награды" if plan.max_reward is None else rub(plan.max_reward)
    minimum = "невозможно при таком резерве" if plan.min_receipt is None else rub(plan.min_receipt)
    lines = [f"Заданий: {plan.tasks} · поступление: {rub(plan.receipt_per_task)} / задание",
             f"Резерв: {plan.reserve_percent}% ({rub(plan.risk_per_task)} / задание)",
             f"Награда: {rub(plan.reward_per_task)} · прочие расходы: {rub(plan.cost_per_task)} / задание",
             f"Остаток на задание: <b>{rub(plan.contribution)}</b>",
             f"Результат по объёму: <b>{rub(plan.result)}</b>",
             f"Максимальная безубыточная награда: {maximum}", f"Минимальное поступление для этой награды: {minimum}"]
    if current is not None:
        baseline = plan.at_reward(current)
        lines += [f"При действующей награде {rub(current)}: {rub(baseline.result)}",
                  f"Изменение результата: {rub(plan.result - baseline.result)}"]
    note = "Риск убытка: даже нулевая награда не покрывает расходы." if plan.max_reward is None else (
        "Риск убытка: заданная награда выше порога." if plan.contribution < 0 else "Порог рассчитан по вашим допущениям.")
    text = screen(f"📈 Результат · {ec.NETWORK_NAMES[kind]}", *lines,
                  details_lines=[note, "Резерв округляется вверх на каждое задание. "
                                 "Постоянные расходы не включены, если не распределены в прочие расходы за задание.",
                                 "Расчёт не является реальной маржой или обещанием дохода. Ставки и правила выплат не изменены."],
                  expandable=True)
    editor = [btn("⚙️ Редактор ставки", f"a:price:{ec.RATE_KEYS[kind]}")] if kind in ec.RATE_KEYS else []
    return text, ikb([btn("🧮 Новый расчёт", f"eco:input:{kind}", "primary")], editor,
                     [btn("⬅️ Сценарии сетей", "eco:net"), btn("🧮 Экономика", "eco:home")])


def _withdrawal_result(ctx: Ctx, plan: ec.WithdrawalScenario):
    current = _rate(ctx, "withdrawal")
    minimum = ctx.price_or_none("WITHDRAW_MIN")
    minimum_percent = "не достигается" if plan.minimum_percent is None else f"{plan.minimum_percent}%"
    lines = [f"Сумма заявки: {rub(plan.amount)} · комиссия: {plan.percent}%",
             f"Удержано: {rub(plan.fee)} · клиенту: {rub(plan.net)}",
             f"Внешние расходы: {rub(plan.external_cost)}",
             f"Расчётный остаток комиссии: <b>{rub(plan.contribution)}</b>",
             f"Минимальная комиссия для покрытия расходов: {minimum_percent}"]
    if plan.net <= 0:
        lines.append("⚠️ Такая комиссия не оставляет положительной выплаты; заявка невозможна.")
    if type(minimum) is int and 0 <= minimum <= MAX_AMOUNT and plan.amount < minimum:
        lines.append(f"⚠️ Сумма ниже действующего минимума {rub(minimum)}.")
    if current is not None:
        baseline = plan.at_percent(current)
        lines += [f"При действующей комиссии {current}%: клиенту {rub(baseline.net)}; остаток {rub(baseline.contribution)}"]
    text = screen("💸 Комиссия вывода · сценарий", *lines,
                  details_lines=["Комиссия округляется вверх, как в существующих правилах вывода. "
                                 "Это расчёт покрытия расходов, а не проверка доступности вывода конкретному клиенту.",
                                 "Нет заявки, списания, изменения комиссии или выплаты."], expandable=True)
    return text, ikb([btn("🧮 Новый расчёт", "eco:input:withdrawal", "primary")],
                     [btn("⚙️ Редактор комиссии", "a:price:WITHDRAW_FEE_PERCENT")], [btn("⬅️ Экономика", "eco:home")])


@router.callback_query(F.data.startswith("eco:"))
async def open_economics(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        await cb.answer(DENIED, show_alert=True)
        return
    snapshot = await state.get_state(), await state.get_data()
    if snapshot[0] not in (None, Economics.scenario.state):
        await cb.answer(ACTIVE, show_alert=True)
        return
    data = cb.data or ""
    kind = None
    try:
        if data == "eco:home":
            text, kb = _home_view(ctx)
        elif data == "eco:auto":
            text,kb = await asyncio.to_thread(autoplan.report,ctx)
        elif data == "eco:ledger":
            text,kb = await asyncio.to_thread(autoplan.ledger,ctx)
        elif data == "eco:setup":
            kind = "auto"
            text = ("<b>Сервер и целевая маржа</b>\n\nВведите два числа через пробел. Стоимость сервера за 30 дней в ₽ "
                    "и желаемый процент прибыли от выручки (от 0 до 99,99).\n\nПример · <code>3000 25</code>\n"
                    "Настройка общая для Creator. Цены не меняются.")
            kb = ikb([btn("Отмена","eco:auto")])
        elif data == "eco:net":
            text, kb = _network_view(ctx)
        elif match := MONTH.fullmatch(data):
            view = _month_view if match[1] == "month" else _boostly_view
            text, kb = await asyncio.to_thread(view, ctx, match[2])
        elif match := INPUT.fullmatch(data):
            kind = match[1]
            text, kb = _prompt(ctx, kind)
        else:
            raise ValueError("Invalid screen")
    except (ValueError, sqlite3.Error, OSError, TypeError, ArithmeticError, KeyError):
        await cb.answer(UNAVAILABLE, show_alert=True)
        return
    if not private_admin(cb, ctx) or (await state.get_state(), await state.get_data()) != snapshot:
        await cb.answer(DENIED, show_alert=True)
        return
    try:
        await show(cb, text, kb)
    except TelegramAPIError:
        await cb.answer(UNAVAILABLE, show_alert=True)
        return
    if not private_admin(cb, ctx) or (await state.get_state(), await state.get_data()) != snapshot:
        await cb.answer(DENIED, show_alert=True)
        return
    if kind is not None:
        await state.set_data({"kind": kind, "issued": int(time.time())})
        await state.set_state(Economics.scenario)
    elif snapshot[0] == Economics.scenario.state:
        await state.clear()
    await cb.answer()


@router.message(Economics.scenario, F.text, ~F.text.startswith("/"))
async def scenario_input(message: Message, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(message, ctx):
        return
    data = await state.get_data()
    kind, issued = data.get("kind"), data.get("issued")
    if (kind not in ("auto", "hosting", "withdrawal", *ec.NETWORK_NAMES) or type(issued) is not int
            or not 0 <= int(time.time()) - issued <= TTL):
        await state.clear()
        await message.answer("Расчёт устарел. Откройте раздел заново.", reply_markup=ikb([btn("🧮 Экономика", "eco:home")]))
        return
    try:
        if kind == "auto":
            plan = autoplan.parse(message.text or "")
            ctx.db.kv_set(autoplan.KEY,json.dumps(plan))
            text,kb = await asyncio.to_thread(autoplan.report,ctx)
        elif kind == "hosting":
            text, kb = _host_result(ctx, ec.parse_hosting(message.text or ""))
        elif kind == "withdrawal":
            text, kb = _withdrawal_result(ctx, ec.parse_withdrawal(message.text or ""))
        else:
            text, kb = _network_result(ctx, kind, ec.parse_network(message.text or ""))
    except ValueError:
        if kind=="auto":
            await message.answer("Введите цену и маржу, например 3000 25. Маржа должна быть меньше 100%.")
            return
        hint = "Три значения; сумма заявки больше нуля." if kind == "withdrawal" else "Пять значений; дни 1–366, резерв 0–100%."
        await message.answer(f"Проверьте числа и разделители. {hint} Суммы до двух знаков, проценты 0–100%. Или /cancel.")
        return
    except (sqlite3.Error, OSError, TypeError, ArithmeticError, KeyError):
        await message.answer(UNAVAILABLE)
        return
    if (not private_admin(message, ctx) or await state.get_state() != Economics.scenario.state
            or await state.get_data() != data):
        return
    await state.clear()
    await show(message, text, kb)
