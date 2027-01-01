"""Админ-панель конструктора (только для ADMIN_IDS)."""
from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import secrets
import time

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child import templates
from creator import admin_desk as desk
from creator import admin_navigation as navigation
from creator import bot_broadcast as bcb
from creator.admin_overview import (
    PERIODS,
    attention_page,
    finance_summary,
    mgram_registrations,
    parse_attention_request,
    provider_summaries,
)
from creator.boostly_rewards import malformed_count, poll_health, review_page, unreviewed_malformed_count
from creator.boostly_rewards import summary as boostly_reward_summary
from creator.config import MONEY_KEYS, PRICE_KEYS
from creator.db import RuntimeBusy
from creator.diagnostics import fleet, issues, runtime_queue, sockets
from creator.finance_center import current_month
from creator.handlers.access import private_admin
from creator.keyboards import BTN_ADMIN, STATUS_TEXT, btn, cancel_kb, ikb, miniapp_btn, pager, status_icon
from creator.miniapp import launch_url
from creator.money import parse_rub, rub
from creator.services import Ctx
from creator.staff_access import reserved
from creator.states import Admin
from creator.tgrass import (
    child_has_pending_withdrawals,
    child_has_reserves,
    child_has_unfinished_payouts,
    child_has_user_balances,
    child_last_activity,
    child_users_for_card,
)
from creator.ui import screen, show

router = Router(name="admin")
log = logging.getLogger("admin")


class IsAdmin(Filter):
    """Re-checked on every admin message, callback and admin FSM input."""
    async def __call__(self, event, ctx: Ctx) -> bool:
        return private_admin(event, ctx)


PAGE = 10
BOT_ACTIONS = ("", "start", "stop", "del", "delask")

def _users_label(ctx: Ctx, bot_id: int) -> str:
    n = child_users_for_card(ctx.sup.bot_dir(bot_id))
    return "н/д" if n is None else str(n)

router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


def _nav_rows(rows: navigation.Rows) -> list[list]:
    return [[btn(link.text, link.data, ButtonStyle.PRIMARY if link.primary else None) for link in row] for row in rows]


def _sections(ctx: Ctx | None, uid: int | None) -> dict[str, navigation.Section]:
    return navigation.sections(
        approver=ctx is not None and uid is not None and uid == ctx.cfg.approver,
        tgrass=ctx is not None and ctx.tgrass is not None,
        piarflow=ctx is not None and ctx.piarflow is not None,
        webhooks=bool(ctx is not None and getattr(ctx, "unsub", None)),
        mgram=bool(ctx is not None and ctx.cfg.mgram_enabled),
    )


def _group_rows(ctx: Ctx | None, uid: int | None) -> dict[str, list[list]]:
    return {key: _nav_rows(section.rows) for key, section in _sections(ctx, uid).items()}


ATTENTION_LABELS = {"all": "Все", "error": "Ошибки", "stopped": "Остановлены", "hosting": "Хостинг"}


def _attention_view(ctx: Ctx, page: int = 0, flt: str = "all"):
    hosting_paid = ctx.price("HOSTING_DAY_PRICE") > 0
    data = attention_page(ctx.db, hosting_paid, page, flt)
    max_users = _cleanup_setting(ctx, "cleanup_max_users")
    lines = [f"Страница {data.page + 1}/{data.pages} · всего {data.filtered_total}"]
    keyboard = []
    for bot in data.rows:
        users = child_users_for_card(ctx.sup.bot_dir(bot["id"]))
        reasons = []
        if bot["status"] == "error":
            reasons.append("ошибка")
        if bot["status"] == "stopped":
            reasons.append("остановлен")
        if hosting_paid and bot["hosting_balance"] <= 0:
            reasons.append("хостинг закончился")
        if users == 0:
            reasons.append("нет пользователей")
        elif users is not None and users <= max_users:
            reasons.append(f"мало пользователей ({users})")
        users_text = "н/д" if users is None else str(users)
        label = f"ID {bot['id']} @{bot['username'] or '—'} · {users_text} 👤"
        keyboard.append([btn(label, f"a:bot:{bot['id']}")])
        lines.append(f"ID {bot['id']} · {html.escape(', '.join(reasons))}")
    if not data.rows:
        lines.append("Проблем для внимания нет." if flt == "all" else "По этой причине ботов нет.")

    def page_cb(p):
        return f"a:attention:{p}" if flt == "all" else f"a:attention:{p}:{flt}"

    nav = pager(data.page, data.pages, page_cb)
    if nav:
        keyboard.append(nav)
    filters = [btn(("✅ " if key == flt else "") + label,
                   "a:attention" if key == "all" else f"a:attention:0:{key}",
                   ButtonStyle.PRIMARY if key == flt else None)
               for key, label in ATTENTION_LABELS.items()]
    keyboard += [filters[:2], filters[2:]]
    keyboard.append([btn("🧹 Открыть очистку", "a:cleanup"), btn("⚠️ Только ошибки", "a:problems")])
    keyboard.append([btn("⬅️ Боты", "a:g:bots")])
    text = screen(
        "🎯 Требуют внимания",
        f"Ботов: {data.filtered_total} · фильтр: {ATTENTION_LABELS[flt]}",
        f"ошибки: {data.errors} · остановлены: {data.stopped} · хостинг: {data.hosting}",
        details_lines=lines,
        expandable=True,
    )
    return text, ikb(*keyboard)


def panel_kb(ctx: Ctx | None = None, uid: int | None = None):
    rows = _nav_rows(navigation.ROOT)
    if ctx is not None and uid is not None and ctx.is_admin(uid):
        items = desk.catalog(_sections(ctx, uid))
        links = [items[k] for k in desk.favorites(ctx.db, uid, items)]
        visible = {b.callback_data for row in rows for b in row}
        extra = [btn(link.text, link.data) for link in links if link.data not in visible]
        rows[-1:-1] = [extra[i:i + 2] for i in range(0, len(extra), 2)]
    return ikb(*rows)


def group_kb(ctx: Ctx | None, uid: int | None, key: str):
    section = _sections(ctx, uid).get(key)
    if section is None:
        return None
    rows = _nav_rows(section.rows + (navigation.footer(key),))
    if key == "settings" and ctx and ctx.is_admin(uid):
        from creator import support_link as link
        from creator.owner_catalog import github_visible

        if github_visible(ctx.db):
            rows.insert(-1, [btn("Скрыть «Хочу такой же Креатор»", "a:github:0")])
        else:
            rows.insert(-1, [btn("Показать «Хочу такой же Креатор»", "a:github:1")])
        if ctx.cfg.bot_token.partition(":")[0] == str(link.HUB):
            if uid == link.DEVELOPER:
                rows.insert(-1, [btn("🛰 Кабинет разработчика", "dh:home")])
        elif uid == link.owner(ctx.cfg):
            rows.insert(-1, [btn("🛠 Помощь разработчика", "ds:home")])
    if key == "more" and ctx is not None and uid is not None and ctx.is_admin(uid):
        url = launch_url(ctx.cfg, ctx.miniapp_ready)
        if url:
            rows.insert(-1, [miniapp_btn(url, admin=True)])
    return ikb(*rows)


def panel_text(ctx: Ctx, uid: int | None = None) -> str:
    """Local dashboard, not a live check of Telegram or provider APIs."""
    data = fleet(ctx.db, ctx.sup)
    queue = runtime_queue(ctx.db)
    problems = issues(ctx.ops.snapshot(), sockets(ctx.cfg, ctx.ops), queue)
    lines=list(navigation.dashboard_lines(data, queue, len(problems)))
    if uid is not None and ctx.is_admin(uid):
        pending=desk.tasks(ctx,uid,snapshot=(data,queue,problems))
        checks=[f"{t.label} · {t.count}" for t in pending
                if t.dest.startswith(("ad:","a:wd:", "a:tgl:", "a:pfl:"))]
        if checks:
            lines.append("  ·  ".join(checks))
    return screen(f"🛠 Админ-панель · меню {navigation.NAV_VERSION}", *lines)


async def leave_form(ctx, uid, state):
    ctx.discard_pending_secrets(uid)
    ctx.deletion_prompts.pop(uid, None)
    bcb.clear_payload(uid)
    await state.clear()


@router.callback_query(F.data == "a:sections")
@router.callback_query(F.data.startswith("a:desk:"))
async def shortcuts(cb: CallbackQuery, state: FSMContext, ctx: Ctx):
    uid = cb.from_user.id
    items = desk.catalog(_sections(ctx, uid))
    raw = "all" if cb.data == "a:sections" else cb.data[7:]
    if raw in {"all","find","favs","queue"}:
        await leave_form(ctx, uid, state)
    elif await state.get_state():
        return await cb.answer("Завершите ввод или откройте /admin.", show_alert=True)
    if raw == "find":
        await state.set_state(Admin.desk_search)
        await show(cb, "🔎 <b>Поиск в админке</b>\nВведите задачу, например «комиссия» или «рассылка». "
                   "Для поиска по ID или @username выберите, кого ищете.",
                   ikb([btn("👤 Клиент","a:usearch"),btn("🤖 Бот","a:botfind")],
                       [btn("Все функции","a:sections"),btn("⭐ Избранное","a:desk:favs")],
                       [btn("← Отмена","a:main")]))
    elif raw == "queue":
        await show(cb, *desk.inbox(ctx, uid))
    elif raw == "all":
        await show(cb, *desk.results(ctx, uid, items, 0, ""))
    elif raw == "favs" or raw.startswith("drop:"):
        if raw != "favs" and not desk.pin(ctx.db,uid,items,raw[5:],False):
            return await cb.answer("Раздел недоступен",show_alert=True)
        await show(cb,*desk.pinned_view(ctx,uid,items))
    elif m := re.fullmatch(r"page:([0-9]{1,3})",raw):
        await show(cb,*desk.results(ctx,uid,items,int(m[1])))
    elif m := re.fullmatch(r"(add|del):([0-9]{1,3}):([a-z0-9:_]+)",raw):
        if not desk.pin(ctx.db,uid,items,m[3],m[1]=="add"):
            return await cb.answer("Раздел недоступен или выбраны все четыре функции.",show_alert=True)
        await show(cb,*desk.results(ctx,uid,items,int(m[2])))
    else:
        return await cb.answer("Кнопка устарела. Откройте /admin.",show_alert=True)
    await cb.answer()


@router.message(Admin.desk_search, F.text, ~F.text.startswith("/"))
async def search_features(message: Message, state: FSMContext, ctx: Ctx):
    uid=message.from_user.id
    await state.clear()
    await show(message,*desk.results(ctx,uid,desk.catalog(_sections(ctx,uid)),0,message.text))


@router.callback_query(F.data == "a:page_info")
async def page_info(cb: CallbackQuery):
    await cb.answer("Текущая страница / всего страниц. Стрелки по краям ведут в начало и конец.")


@router.message(Command("admin"))
@router.message(F.text == BTN_ADMIN)
async def panel(message: Message, state: FSMContext, ctx: Ctx) -> None:
    await leave_form(ctx, message.from_user.id, state)
    await show(message, panel_text(ctx,message.from_user.id), panel_kb(ctx, message.from_user.id))


@router.callback_query(F.data.startswith("a:g:"))
async def panel_group(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    key = cb.data[4:]
    section = _sections(ctx, cb.from_user.id).get(key)
    if section is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    # Section navigation cancels unsent form data just like returning to the root.
    await leave_form(ctx, cb.from_user.id, state)
    kb = group_kb(ctx, cb.from_user.id, key)
    lines = [section.description]
    if key == "clients":
        lines.append("Ответ клиенту: <code>/reply ID текст</code>")
    parent = navigation.PARENTS[key][1] + " / " if key in navigation.PARENTS else ""
    await show(cb, screen(f"Панель / {parent}{section.title}", *lines), kb)
    await cb.answer()


@router.callback_query(F.data.in_({"a:github:0", "a:github:1"}))
async def github_menu(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    from creator.owner_catalog import GITHUB_MENU_KEY

    if not private_admin(cb, ctx):
        return await cb.answer("Нет доступа", show_alert=True)
    uid = cb.from_user.id
    await leave_form(ctx, uid, state)
    value = cb.data[-1]
    with ctx.db.tx():
        ctx.db.kv_set(GITHUB_MENU_KEY, value)
        ctx.db.log_admin(uid, "github_menu", "home", value)
    section = _sections(ctx, uid)["settings"]
    text = "Кнопка скрыта" if value == "0" else "Кнопка включена"
    await show(cb, screen(section.title, text + ". Откройте /start для проверки."), group_kb(ctx, uid, "settings"))
    await cb.answer(text)


@router.callback_query(F.data == "a:main")
async def panel_cb(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    await leave_form(ctx, cb.from_user.id, state)
    await show(cb, panel_text(ctx,cb.from_user.id), panel_kb(ctx, cb.from_user.id))
    await cb.answer()


@router.message(Command("reply"))
async def reply(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split(maxsplit=1)
    if len(args) < 2 or not args[0].isdigit():
        await message.answer("Формат: /reply ID текст")
        return
    try:
        await message.bot.send_message(int(args[0]), f"📩 <b>Ответ администратора:</b>\n\n{html.escape(args[1])}")
        await message.answer("✅ Отправлено")
    except Exception as e:  # noqa: BLE001
        await message.answer(f"❌ Не доставлено: {html.escape(str(e))}")


@router.callback_query(F.data == "a:stats")
async def stats(cb: CallbackQuery, ctx: Ctx) -> None:
    s = ctx.db.stats()
    data = fleet(ctx.db, ctx.sup)
    errors, stopped = data.errors, data.stopped
    low_host = ctx.db.scalar("SELECT COUNT(*) FROM bots WHERE deleted=0 AND hosting_balance<=0") or 0
    await cb.message.edit_text(
        "📊 <b>Статистика и здоровье</b>\n\n"
        f"👤 Пользователей: {s['users_total']} (сегодня +{s['users_today']})\n"
        f"🤖 Ботов: {s['bots_total']}, запущено: {s['bots_running']} (по супервизору: {data.live})\n"
        f"⚠️ Ошибок: {errors} · остановлено: {stopped} · хостинг ≤0: {low_host}\n"
        f"💳 Оплат всего: {rub(s['payments_total'])}, сегодня: {rub(s['payments_today'])}\n"
        f"💼 Сумма балансов пользователей: {rub(s['balances'])}\n\n"
        f"<blockquote expandable>Забанены: {data.banned} · удалены: {data.deleted}\n"
        f"Магазинов LavePay: {data.shops}. Не проверка ответа Telegram.</blockquote>",
        reply_markup=ikb(
            [btn("⚠️ Проблемные", "a:problems"), btn("🧹 Очистка", "a:cleanup")],
            [btn("⬅️ Система", "a:g:system"), btn("🏠 Панель", "a:main")],
        ),
    )
    await cb.answer()


@router.callback_query(F.data == "a:attention")
@router.callback_query(F.data.startswith("a:attention:"))
async def attention(cb: CallbackQuery, ctx: Ctx) -> None:
    request = parse_attention_request(cb.data or "")
    if request is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    text, kb = _attention_view(ctx, *request)
    await show(cb, text, kb)
    await cb.answer()


REPORT_PERIOD_LABELS = {7: "7 дней", 30: "30 дней", 0: "Всё время"}
PAYMENT_LABELS = {"topup": "Пополнения", "create": "Создание", "host": "Хостинг", "vip": "VIP", "other": "Прочее"}


def _report_period(data: str) -> int | None:
    match = re.fullmatch(r"a:(?:economy|monetization):(7|30|0)", data)
    return int(match[1]) if match else None


def _period_buttons(action: str, days: int) -> list:
    return [btn(("✅ " if p == days else "") + REPORT_PERIOD_LABELS[p], f"a:{action}:{p}",
                ButtonStyle.PRIMARY if p == days else None) for p in PERIODS]


@router.callback_query(F.data.startswith("a:economy:"))
async def economy(cb: CallbackQuery, ctx: Ctx) -> None:
    days = _report_period(cb.data or "")
    if days is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    data = finance_summary(ctx.db, days)
    text = screen(
        "📊 Финансовая сводка",
        f"Период: {REPORT_PERIOD_LABELS[days]}",
        f"Записанные платежи: <b>{rub(data.payment_total)}</b> · {data.payment_count} шт.",
        details_lines=[f"{label}: {rub(data.payment_kinds.get(key, 0))}" for key, label in PAYMENT_LABELS.items()],
    )
    text += "\n\n" + screen(
        "Состояние на сейчас (не зависит от периода)",
        f"Положительные балансы пользователей: {rub(data.user_positive_balances)}",
        f"Остатки хостинга: {rub(data.hosting_positive_balances)}",
        f"Ожидают вывода: {data.pending_withdrawals} · к выплате {rub(data.pending_withdrawal_net)}",
        f"Платежи ожидают обработки: {data.pending_payment_jobs}",
        details_lines=["Платежи — оборот по записям, не чистая прибыль. Пополнения не являются прибылью.",
                       "Суммы балансов и выводов показаны отдельно; не складывайте их с оборотом.",
                       "Комиссии провайдеров, расходы и реальные поступления в этом отчёте не сверяются."],
        expandable=True,
    )
    rows = [_period_buttons("economy", days), [btn("📊 Монетизация", f"a:monetization:{days}")],
            [btn("💰 Сверка поступлений", "a:cash"), btn("🧾 Выписки", "a:evidence")],
            [btn("🛡 Обязательства", "a:obligations")],
            [btn("💳 LavePay", "a:lave:0"), btn("💰 Цены", "a:prices")]]
    if cb.from_user.id == ctx.cfg.approver:
        rows.append([btn("💸 Заявки на вывод", "a:wd:0")])
    rows.append([btn("⬅️ Финансы", "a:g:fin")])
    await show(cb, text, ikb(*rows))
    await cb.answer()


@router.callback_query(F.data.startswith("a:monetization:"))
async def monetization(cb: CallbackQuery, ctx: Ctx) -> None:
    days = _report_period(cb.data or "")
    if days is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    from creator.income_center import platform
    n = platform(ctx.db, str(days) if days else "all")
    lines = [f"<b>Сеть Креатора и ОП</b> · оплачено {n['count']} · оборот {n['total']}",
             f"Исполнители {n['workers']} · площадки {n['publishers']} · комиссия {n['fees']}", ""]
    for item in provider_summaries(ctx.db, days):
        lines += [f"<b>{item.name}</b> · ожидают {item.pending} · одобрено {item.approved}",
                  f"Отклонено {item.rejected} · отключено {item.disabled}",
                  f"Зачтено операций: {item.count} · начислено до корректировок {rub(item.gross_credits)}", ""]
    lines += [f"<b>MGRAM</b> · записей подключения: {mgram_registrations(ctx.db)}",
              "Сумма начислений MGRAM здесь не учитывается."]
    text = screen(
        "📊 Монетизация и заявки",
        f"Начисления за период: {REPORT_PERIOD_LABELS[days]}",
        "Статусы — по действующим (не удалённым) ботам на сейчас.",
        details_lines=lines,
    )
    text += ("\n\n<i>Это записи конструктора, не баланс провайдера и не прибыль. История начислений включает удалённые боты. "
             "Отписки, удержания и комиссии не вычтены. Доступность сетей не проверяется.</i>")
    rows = [_period_buttons("monetization", days)]
    if ctx.is_admin(cb.from_user.id):
        rows.append([btn("Биржа", "ad:settings"), btn("Сеть и ОП", "net:admin")])
    links = []
    if ctx.tgrass is not None:
        links.append(btn("TGrass", "a:tg"))
    if ctx.piarflow is not None:
        links.append(btn("PiarFlow", "a:pf"))
    rows.append(links)
    rows += [[btn("📊 Начисления сетей", "a:netfin"), btn("💰 Сверка поступлений", "a:cash")],
             [btn("🔎 Архив начислений Boostly", "a:blreview:0")],
             [btn("🔑 Ключи", "ik:home"), btn("📊 Финансы", f"a:economy:{days}")],
             [btn("⬅️ Монетизация", "a:g:integ")]]
    await show(cb, text, ikb(*rows))
    await cb.answer()



BOOSTLY_REVIEW_REASONS = {
    "ambiguous_attribution": "несколько ботов показали задание",
    "missing_attribution": "нет записи выдачи",
    "inactive_attribution": "бот отключён или удалён",
    "missing_paid_amount": "нет положительной суммы оплаты",
    "cancelled_after_release": "отмена после начисления",
    "legacy_cancelled": "отмена старого начисления",
    "existing_credit": "обнаружено ранее зачисленное задание",
    "missing_owner": "владелец отсутствует в базе",
}


@router.callback_query(F.data.regexp(r"^a:blreview:[0-9]{1,9}$"))
async def boostly_review(cb: CallbackQuery, ctx: Ctx) -> None:
    data = boostly_reward_summary(ctx.db)
    items, page, pages = review_page(ctx.db, int(cb.data.rsplit(":", 1)[1]), size=5)
    polled, drained, duplicates = poll_health(ctx.db)

    def age(ts: int) -> str:
        return f"{max(0, int(time.time()) - ts) // 60} мин назад" if ts else "нет данных"

    lines = [
        f"Ожидают оплаты: {data.awaiting_payment} · {rub(data.awaiting_payment_kop)}",
        f"Оплачено, удержано: {data.paid_held} · {rub(data.paid_held_kop)}",
        f"Зачислено по новым правилам: {data.released} · {rub(data.released_kop)}",
        f"Отменено: {data.cancelled} · требуют сверки: {data.review}",
        f"Опрос событий: {age(polled)} · очередь прочитана: {age(drained)}",
        f"Исторические дубли задач: {duplicates}",
        f"Некорректные события: {malformed_count(ctx.db)} · не сверены: {unreviewed_malformed_count(ctx.db)}",
        "⚠️ Сеть отключена; старые удержания требуют сверки, автоматического начисления нет.",
        "", f"<b>Спорные операции · {page + 1}/{pages}</b>",
    ]
    for item in items:
        reason = BOOSTLY_REVIEW_REASONS.get(item["reason"], "требуется проверка")
        lines += [f"• {reason} · {rub(item['reward_kop'])}",
                  f"Бот: {item['bot_id'] or '—'} · владелец: {item['owner_id'] or '—'}",
                  f"Пользователь: {item['tg_user_id']} · задание: <code>{html.escape(item['task_id'])}</code>"]
    if not items:
        lines.append("Спорных операций нет.")
    text = screen("🔎 Архив начислений Boostly", *lines)
    text += "\n\n<i>Только чтение. Спорные операции не начисляются автоматически. Старые начисления не списываются.</i>"
    nav = []
    if page > 0:
        nav.append(btn("◀️", f"a:blreview:{page - 1}"))
    if page + 1 < pages:
        nav.append(btn("▶️", f"a:blreview:{page + 1}"))
    rows = [nav] if nav else []
    rows += [[btn("🔄 Обновить", f"a:blreview:{page}")],
             [btn("⬅️ Монетизация", "a:monetization:7"), btn("💰 Финансы", "a:g:fin")]]
    await show(cb, text, ikb(*rows))
    await cb.answer()


def show_price(key: str, value: int | None) -> str:
    if value is None:
        return "не задана"
    return rub(value) if key in MONEY_KEYS else str(value)


PRICE_GROUPS = [
    ("Шаблоны", ["PRICE_CLICKER", "PRICE_REFBOT", "PRICE_STARBOT", "PRICE_MICROTASKS", "PRICE_DIGISHOP",
                             "PRICE_GRAM"]),
    ("Хостинг и VIP", ["HOSTING_DAY_PRICE", "START_HOSTING_DAYS", "VIP_PRICE"]),
    ("Проценты", ["REF_PERCENT", "RESALE_FEE_PERCENT"]),
    ("LavePay", ["LAVE_USD_RUB"]),
    ("Вывод", ["WITHDRAW_MIN", "WITHDRAW_FEE_PERCENT"]),
    ("TGrass", ["TGRASS_REWARD", "TGRASS_MIN_USERS"]),
    ("PiarFlow", ["PIARFLOW_REWARD", "PIARFLOW_MIN_USERS"]),
]


def price_groups(ctx):
    return [(title, [k for k in keys if k in PRICE_KEYS
                     and (ctx.tgrass is not None or not k.startswith("TGRASS_"))
                     and (ctx.piarflow is not None or not k.startswith("PIARFLOW_"))])
            for title,keys in PRICE_GROUPS]


def price_parent(key):
    return next((f"a:tariff:{i}" for i,(_,keys) in enumerate(PRICE_GROUPS) if key in keys),"a:prices")


@router.callback_query(F.data == "a:prices")
@router.callback_query(F.data.startswith("a:tariff:"))
async def prices(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    groups=price_groups(ctx)
    if cb.data == "a:prices":
        links=[btn(title, f"a:tariff:{i}") for i,(title,keys) in enumerate(groups) if keys]
        rows=[links[i:i+2] for i in range(0,len(links),2)]
        rows.append([btn("← Финансы","a:g:fin"),btn("🏠 Панель","a:main")])
        text="🏷 <b>Цены и тарифы</b>\nВыберите категорию, чтобы посмотреть или изменить цену."
    else:
        m=re.fullmatch(r"a:tariff:([0-9])",cb.data)
        if not m or int(m[1])>=len(groups) or not groups[int(m[1])][1]:
            return await cb.answer("Категория недоступна",show_alert=True)
        title,keys=groups[int(m[1])]
        rows=[[btn(f"{PRICE_KEYS[k]}: {show_price(k,ctx.price_or_none(k))}",f"a:price:{k}")] for k in keys]
        rows.append([btn("← Все тарифы","a:prices"),btn("🏠 Панель","a:main")])
        text=f"🏷 <b>Тарифы / {title}</b>\nНажмите на значение, чтобы изменить."
    await leave_form(ctx,cb.from_user.id,state)
    await show(cb,text,ikb(*rows))
    await cb.answer()


@router.callback_query(F.data == "a:prices:boostly")
async def retired_prices(cb: CallbackQuery) -> None:
    await cb.answer("Эта сеть отключена.", show_alert=True)


@router.callback_query(F.data.startswith("a:price:"))
async def price_pick(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    key = cb.data.split(":", 2)[2]
    if key not in PRICE_KEYS:
        await cb.answer()
        return
    await state.set_state(Admin.price)
    await state.update_data(key=key)
    current = show_price(key, ctx.price_or_none(key))
    hint = "сумма в ₽ (225 или 4,50)" if key in MONEY_KEYS else "целое число ≥ 0"
    await cb.message.edit_text(
        f"💰 <b>{PRICE_KEYS[key]}</b>\n\n"
        f"Сейчас: <b>{current}</b>\n"
        f"Введите новое значение ({hint}):",
        reply_markup=cancel_kb(price_parent(key)),
        disable_web_page_preview=True,
    )
    await cb.answer()


@router.message(Admin.price, F.text)
async def price_set(message: Message, state: FSMContext, ctx: Ctx) -> None:
    raw = message.text.strip()
    key = (await state.get_data()).get("key")
    if key not in PRICE_KEYS:
        await state.clear()
        await message.answer("Этот тариф больше недоступен.")
        return
    if key in MONEY_KEYS:
        value = parse_rub(raw)
        if value is None:
            await message.answer("Введите сумму в ₽, например 225 или 4,50.")
            return
    else:
        if not raw.isdigit():
            await message.answer("Введите целое число ≥ 0.")
            return
        value = int(raw)
    if key == "LAVE_USD_RUB" and value < 1:
        await message.answer("Значение должно быть ≥ 1.")
        return
    await state.clear()
    with ctx.db.tx():
        ctx.db.kv_set(f"price:{key}", str(value))
        ctx.db.log_admin(message.from_user.id, "price", target=key, detail=f"new={value}")
    await message.answer(f"✅ {PRICE_KEYS[key]}: {show_price(key, value)}",
                         reply_markup=ikb([btn("← К тарифам", price_parent(key)),btn("🏠 Панель","a:main")]))


@router.callback_query(F.data == "a:bc")
async def bc(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Admin.broadcast)
    await cb.message.edit_text("📢 Пришлите сообщение для рассылки всем пользователям конструктора.",
                               reply_markup=cancel_kb("a:g:bc"))
    await cb.answer()


@router.message(Admin.broadcast)
async def bc_preview(message: Message, state: FSMContext, ctx: Ctx) -> None:
    ids = ctx.db.all_user_ids()
    await state.update_data(bc_ids=len(ids), bc_chat=message.chat.id, bc_msg=message.message_id)
    await message.answer(
        f"👁 Предпросмотр. Отправить {len(ids)} пользователям?",
        reply_markup=ikb(
            [btn(f"✅ Отправить {len(ids)}", "a:bcgo")],
            [btn("❌ Отмена", "a:g:bc")],
        ),
    )


@router.callback_query(F.data == "a:bcgo")
async def bc_send(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    data = await state.get_data()
    await state.clear()
    chat_id = data.get("bc_chat")
    msg_id = data.get("bc_msg")
    if not chat_id or not msg_id:
        await cb.answer("Сначала пришлите сообщение", show_alert=True)
        return
    ids = ctx.db.all_user_ids()
    await cb.message.edit_text(f"🚀 Рассылка запущена: {len(ids)} получателей.")
    await cb.answer()

    async def run() -> None:
        ok = fail = 0
        for uid in ids:
            try:
                await cb.bot.copy_message(uid, chat_id, msg_id)
                ok += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
                fail += 1
            except TelegramForbiddenError:
                fail += 1
            except Exception:  # noqa: BLE001
                fail += 1
            await asyncio.sleep(0.05)
        await cb.bot.send_message(cb.from_user.id, f"✅ Рассылка завершена: доставлено {ok}, ошибок {fail}.")

    asyncio.create_task(run())



@router.callback_query(F.data == "a:bcb")
async def bcb_start(cb: CallbackQuery, state: FSMContext) -> None:
    bcb.clear_payload(cb.from_user.id)
    await state.set_state(Admin.broadcast_bots)
    await cb.message.edit_text(
        "📢 Рассылка по пользователям <b>всех дочерних ботов</b> (кроме удалённых).\n"
        "Сообщение уйдёт от имени каждого бота его игрокам.\n"
        "Пришлите текст или медиа. Дальше будет подсчёт получателей и подтверждение. "
        "Автоматических рассылок нет.",
        reply_markup=cancel_kb("a:g:bc"),
    )
    await cb.answer()


@router.message(Admin.broadcast_bots)
async def bcb_preview(message: Message, state: FSMContext, ctx: Ctx) -> None:
    if not bcb.can_relay(message):
        await message.answer(
            "Этот тип сообщения не поддерживается. Пришлите текст, фото, видео, документ, "
            "анимацию, аудио или голосовое.",
            reply_markup=cancel_kb("a:g:bc"),
        )
        return
    targets = bcb.collect_recipient_counts(ctx.db, ctx.sup.bot_dir)
    total = sum(len(ids) for _bot, ids in targets)
    bcb.store_payload(message.from_user.id, message)
    await state.update_data(bcb_ready=True, bcb_total=total, bcb_bots=len(targets))
    await message.answer(
        f"👁 Предпросмотр рассылки по дочерним ботам.\n\n"
        f"Ботов с получателями: {len(targets)}\n"
        f"Всего получателей: {total}\n\n"
        "Сообщение уйдёт от имени каждого бота. Запуск только этой кнопкой, "
        "после перезапуска рассылка сама не продолжится.",
        reply_markup=ikb(
            [btn(f"✅ Отправить {total}", "a:bcbgo")],
            [btn("❌ Отмена", "a:g:bc")],
        ),
    )


@router.callback_query(F.data == "a:bcbgo")
async def bcb_send(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    data = await state.get_data()
    source = bcb.pop_payload(cb.from_user.id)
    await state.clear()
    if not data.get("bcb_ready") or source is None:
        await cb.answer("Сначала пришлите сообщение и подтвердите отправку", show_alert=True)
        return
    if bcb.is_busy():
        await cb.answer("Уже идёт другая рассылка по ботам", show_alert=True)
        return
    targets = bcb.collect_recipient_counts(ctx.db, ctx.sup.bot_dir)
    total = sum(len(ids) for _b, ids in targets)
    await cb.message.edit_text(
        f"🚀 Рассылка по ботам запущена: {len(targets)} ботов, {total} получателей."
    )
    await cb.answer()
    ctx.db.log_admin(
        cb.from_user.id, "broadcast_bots",
        detail=f"bots={len(targets)} recipients={total}",
    )
    notify_bot = cb.bot
    admin_id = cb.from_user.id
    session = cb.bot.session

    async def run() -> None:
        async with bcb.lock():
            ok, fail = await bcb.run_broadcast(
                db=ctx.db,
                session=session,
                source=source,
                targets=targets,
                admin_id=admin_id,
            )
        await notify_bot.send_message(
            admin_id,
            f"✅ Рассылка по ботам завершена: доставлено {ok}, ошибок {fail}.",
        )

    bcb.spawn(run())


FILTERS = ("all", "banned", "withbots", "nonzero")
FILTER_LABEL = {"all": "все", "banned": "забаненные", "withbots": "с ботами", "nonzero": "баланс ≠ 0"}

def _user_where(flt: str) -> tuple[str, list]:
    if flt == "banned":
        return "WHERE banned=1", []
    if flt == "withbots":
        return "WHERE id IN (SELECT owner_id FROM bots WHERE deleted=0)", []
    if flt == "nonzero":
        return "WHERE balance != 0", []
    return "", []

@router.callback_query(F.data == "a:users")
async def users(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    await state.clear()
    await _show_user_list(cb, ctx, page=0, flt="all")

async def _show_user_list(cb: CallbackQuery, ctx: Ctx, page: int, flt: str, search: str = "") -> None:
    if flt not in FILTERS:
        flt = "all"
    where, args = _user_where(flt)
    if search:
        like = f"%{search}%"
        extra = "(id=? OR username LIKE ? OR full_name LIKE ?)"
        where = (where + " AND " if where else "WHERE ") + extra
        args = args + [int(search) if search.isdigit() else -1, like, like]
    total = ctx.db.scalar(f"SELECT COUNT(*) FROM users {where}", *args) or 0
    pages = max(1, -(-total // PAGE))
    page = max(0, min(page, pages - 1))
    rows = ctx.db.all(
        f"SELECT id, username, full_name, balance, banned FROM users {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        *args, PAGE, page * PAGE,
    )
    details = []
    kb_rows = []
    for r in rows:
        mark = "🚫" if r["banned"] else "✅"
        name = (r["username"] and f"@{r['username']}") or (r["full_name"] or str(r["id"]))
        kb_rows.append([btn(f"{mark} {name[:24]} · {rub(r['balance'])}", f"a:user:{r['id']}")])
        details.append(f"{mark} ID {r['id']} · {html.escape(name)} · {rub(r['balance'])}")
    nav = pager(page, pages, lambda n: f"a:ulist:{n}:{flt}")
    if nav:
        kb_rows.append(nav)
    kb_rows.append([btn("🔎 Поиск", "a:usearch"), btn("Фильтры",f"a:filter:users:{page}:{flt}")])
    kb_rows.append([btn("⬅️ Клиенты", "a:g:clients"),btn("🏠 Панель","a:main")])
    main = [f"{FILTER_LABEL.get(flt, flt)} · стр. {page + 1}/{pages} · всего {total}"]
    if search:
        main.append(f"Поиск: <code>{html.escape(search)}</code>")
    text = screen(
        "👤 Пользователи",
        *main,
        details_lines=details if details else ["Пусто"],
        expandable=True,
    )
    await show(cb, text, ikb(*kb_rows))
    await cb.answer()

@router.callback_query(F.data.startswith("a:ulist:"))
async def user_list(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or parts[3] not in FILTERS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await _show_user_list(cb, ctx, int(parts[2]), parts[3])

@router.callback_query(F.data == "a:usearch")
async def user_search_start(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Admin.user_lookup)
    await cb.message.edit_text("🔎 Пришлите ID, @username или фрагмент имени:", reply_markup=cancel_kb("a:g:clients"))
    await cb.answer()


def user_card(ctx: Ctx, uid: int, bot_page: int = 0):
    u = ctx.db.user(uid)
    if not u:
        return None, None
    total_bots = ctx.db.scalar("SELECT COUNT(*) FROM bots WHERE owner_id=? AND deleted=0", uid) or 0
    pages = max(1, -(-total_bots // PAGE)) if total_bots else 1
    bot_page = max(0, min(bot_page, pages - 1))
    slice_ = ctx.db.all("SELECT id FROM bots WHERE owner_id=? AND deleted=0 ORDER BY id LIMIT ? OFFSET ?",
                        uid, PAGE, bot_page * PAGE)
    ids = ", ".join(str(b["id"]) for b in slice_) or "—"
    created = time.strftime("%Y-%m-%d", time.localtime(u["created_at"])) if u["created_at"] else "—"
    text = (f"👤 <b>{html.escape(u['full_name'] or '')}</b> "
            f"{('@' + html.escape(u['username'])) if u['username'] else ''}\n"
            f"ID: <code>{uid}</code>\nБаланс: {rub(u['balance'])}\nРефералов: {ctx.db.referrals_count(uid)}\n"
            f"Ботов: {total_bots} (стр. {bot_page + 1}/{pages}: {ids})\n"
            f"Регистрация: {created}\n"
            f"Статус: {'🚫 забанен' if u['banned'] else '✅ активен'}")
    links = [btn(f"🤖 ID {b['id']}", f"a:bot:{b['id']}") for b in slice_]
    nav = []
    if bot_page > 0:
        nav.append(btn("⬅️ боты", f"a:uc:{uid}:{bot_page - 1}"))
    if bot_page < pages - 1:
        nav.append(btn("➡️ боты", f"a:uc:{uid}:{bot_page + 1}"))
    rows = [[btn("📜 Операции",f"a:uhist:{uid}:0"),btn("🗂 CRM клиента",f"crm:client:{uid}")],
            [btn("⚙️ Управление",f"a:manage:user:{uid}")]]
    if links:
        rows.extend([links[i:i + 2] for i in range(0, len(links), 2)])
    if nav:
        rows.append(nav)
    rows.append([btn("⬅️ К списку", "a:ulist:0:all"), btn("🏠 Панель", "a:main")])
    return text, ikb(*rows)


@router.message(Admin.user_lookup, F.text)
async def user_lookup(message: Message, state: FSMContext, ctx: Ctx) -> None:
    raw = message.text.strip().lstrip("@")
    if raw.isdigit():
        uid = int(raw)
        text, kb = user_card(ctx, uid)
        if text:
            await state.clear()
            await message.answer(text, reply_markup=kb)
            return
    # fragment search
    like = f"%{raw}%"
    rows = ctx.db.all(
        "SELECT id FROM users WHERE username LIKE ? OR full_name LIKE ? OR id=? ORDER BY id DESC LIMIT 5",
        like, like, int(raw) if raw.isdigit() else -1,
    )
    if not rows:
        await message.answer("Ничего не найдено. Попробуйте другой запрос или /cancel.")
        return
    if len(rows) == 1:
        await state.clear()
        text, kb = user_card(ctx, rows[0]["id"])
        await message.answer(text, reply_markup=kb)
        return
    kb = ikb(*[[btn(f"ID {r['id']}", f"a:user:{r['id']}")] for r in rows],
              [btn("⬅️ К списку", "a:ulist:0:all")])
    await message.answer(f"Найдено несколько ({len(rows)}). Выберите:", reply_markup=kb)
    await state.clear()


@router.callback_query(F.data.startswith("a:manage:"))
async def manage(cb: CallbackQuery, ctx: Ctx):
    match=re.fullmatch(r"a:manage:(user|bot):([1-9][0-9]{0,17})",cb.data)
    if not match:
        return await cb.answer("Кнопка устарела",show_alert=True)
    uid=int(match[2])
    ctx.deletion_prompts.pop(cb.from_user.id,None)
    if match[1]=="user":
        u=ctx.db.user(uid)
        if not u:
            return await cb.answer("Клиент не найден",show_alert=True)
        text=f"👤 <b>Клиент {uid}</b> · {rub(u['balance'])}"
        rows=[[btn("💰 Изменить баланс",f"a:ubal:{uid}",ButtonStyle.PRIMARY)]]
        if not reserved(ctx.cfg,uid):
            rows.append([btn("🔐 Права сотрудника",f"a:staff:edit:{uid}")])
        rows.append([btn("✅ Разблокировать" if u["banned"] else "🚫 Заблокировать",f"a:uban:{uid}",
                         ButtonStyle.SUCCESS if u["banned"] else ButtonStyle.DANGER)])
        rows.append([btn("← К клиенту",f"a:user:{uid}"),btn("🏠 Панель","a:main")])
    else:
        row=ctx.db.bot(uid)
        if not row:
            return await cb.answer("Бот не найден",show_alert=True)
        text=f"🤖 <b>Бот {uid}</b> · {STATUS_TEXT.get(row['status'],'Статус неизвестен')}"
        rows=[[btn("▶️ Запустить",f"a:bot:{uid}:start"),btn("⏹ Остановить",f"a:bot:{uid}:stop")],
              [btn("🗑 Удалить бота",f"a:bot:{uid}:delask",ButtonStyle.DANGER)],
              [btn("← К боту",f"a:bot:{uid}"),btn("🏠 Панель","a:main")]]
    await show(cb,text,ikb(*rows))
    await cb.answer()


@router.callback_query(F.data.startswith("a:uban:"))
async def user_ban(cb: CallbackQuery, ctx: Ctx) -> None:
    m=re.fullmatch(r"a:uban:([1-9][0-9]{0,17})(?::([A-Za-z0-9_-]{12}))?",cb.data)
    if not m or not (u:=ctx.db.user(int(m[1]))):
        return await cb.answer("Клиент не найден",show_alert=True)
    uid=int(m[1])
    ids=[uid,int(u["banned"])]
    if not m[2]:
        token=_confirm_batch(ctx,cb.from_user.id,"account",ids)
        verb="Разблокировать" if u["banned"] else "Заблокировать"
        await show(cb,f"{verb} клиента <code>{uid}</code>?",
                   ikb([btn("Да, "+verb.lower(),f"a:uban:{uid}:{token}",ButtonStyle.DANGER)],
                       [btn("← Отмена",f"a:manage:user:{uid}")]))
    elif _consume_batch(ctx,cb.from_user.id,"account",ids,m[2]):
        new_banned=not u["banned"]
        with ctx.db.tx():
            ctx.db.set_banned(uid,new_banned)
            ctx.db.log_admin(cb.from_user.id,"ban" if new_banned else "unban",
                             target=str(uid),detail="banned" if new_banned else "unbanned")
        await show(cb,*user_card(ctx,uid))
    else:
        return await cb.answer("Подтверждение устарело",show_alert=True)
    await cb.answer()


@router.callback_query(F.data.startswith("a:ubal:"))
async def user_bal(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Admin.user_balance)
    await state.update_data(uid=int(cb.data.rsplit(":", 1)[1]))
    await cb.message.answer("Введите изменение баланса в ₽ (например 100, -50 или 12,50):", reply_markup=cancel_kb("a:main"))
    await cb.answer()


@router.message(Admin.user_balance, F.text)
async def user_bal_set(message: Message, state: FSMContext, ctx: Ctx) -> None:
    delta = parse_rub(message.text, allow_negative=True)
    if delta is None:
        await message.answer("Введите сумму в ₽, например 100, -50 или 12,50.")
        return
    data = await state.get_data()
    uid = data["uid"]
    await state.clear()
    new = ctx.db.change_balance(uid, delta, "admin", f"Администратор {message.from_user.id}", allow_negative=True)
    ctx.db.log_admin(message.from_user.id, "balance", target=str(uid),
                     detail=f"delta={delta} new={new}")
    text, kb = user_card(ctx, uid)
    await message.answer(f"✅ Баланс <code>{uid}</code>: {rub(new)}")
    if text:
        await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("a:uc:"))
async def user_card_page(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    text, kb = user_card(ctx, int(parts[2]), int(parts[3]))
    if not text:
        await cb.answer("Не найден", show_alert=True)
        return
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()

@router.callback_query(F.data.startswith("a:uhist:"))
async def user_history(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    uid, page = int(parts[2]), int(parts[3])
    u = ctx.db.user(uid)
    if not u:
        await cb.answer("Не найден", show_alert=True)
        return
    total = ctx.db.scalar("SELECT COUNT(*) FROM transactions WHERE user_id=?", uid) or 0
    PAGEH = 8
    pages = max(1, -(-total // PAGEH))
    page = max(0, min(page, pages - 1))
    slice_ = ctx.db.all("SELECT * FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
                        uid, PAGEH, page * PAGEH)
    lines = [f"📜 <b>История операций</b> · <code>{uid}</code> · стр. {page + 1}/{pages}"]
    for r in slice_:
        when = time.strftime("%m-%d %H:%M", time.localtime(r["created_at"]))
        lines.append(f"{when} · {rub(r['amount'])} · {html.escape(r['kind'] or '')} · {html.escape((r['comment'] or '')[:40])}")
    if not slice_:
        lines.append("Пусто")
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"a:uhist:{uid}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("➡️", f"a:uhist:{uid}:{page + 1}"))
    kb = ikb(*( [nav] if nav else [] ), [btn("⬅️ К карточке", f"a:user:{uid}")])
    await show(cb, "\n".join(lines), kb)
    await cb.answer()

@router.callback_query(F.data == "a:user")
@router.callback_query(F.data.startswith("a:user:"))
async def user_open(cb: CallbackQuery, ctx: Ctx) -> None:
    raw = (cb.data or "").split(":")
    if len(raw) != 3 or not re.fullmatch(r"[0-9]{1,18}", raw[2]):
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    text, kb = user_card(ctx, int(raw[2]))
    if not text:
        await cb.answer("Не найден", show_alert=True)
        return
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()


TEMPLATE_FILTERS = ("clicker", "refbot", "starbot", "microtasks", "digishop", "gram")
STATUS_FILTERS = ("running", "stopped", "error", "deleted")
BOT_FILTERS = ("all", *TEMPLATE_FILTERS, *STATUS_FILTERS)
BOT_FILTER_LABEL = {
    "all": "все", "clicker": "кликер", "refbot": "реф", "starbot": "звезда", "microtasks": "задания",
    "digishop": "магазин", "gram": "GRAM",
    "running": "запущены", "stopped": "остановлены", "error": "ошибки", "deleted": "удалённые",
}


def bot_filter_rows(make) -> list[list]:
    """Compact filter block: templates in rows of three, statuses in one row.
    Статус error выделен красным, running синим; callback остаётся тем, что строит make()."""
    kinds = [make(f) for f in ("all", *TEMPLATE_FILTERS)]
    styles = {"error": ButtonStyle.DANGER, "running": ButtonStyle.PRIMARY}
    status_btns = []
    for f in STATUS_FILTERS:
        b = make(f)
        if f in styles:
            b = b.model_copy(update={"style": styles[f]})
        status_btns.append(b)
    return [kinds[:3], kinds[3:5], kinds[5:], status_btns[:2],status_btns[2:]]


@router.callback_query(F.data.startswith("a:filter:"))
async def filters(cb: CallbackQuery):
    m=re.fullmatch(r"a:filter:(bots|users):([0-9]{1,6}):([a-z]+)",cb.data)
    if not m or m[3] not in (BOT_FILTERS if m[1]=="bots" else FILTERS):
        return await cb.answer("Кнопка устарела",show_alert=True)
    if m[1]=="bots":
        rows=bot_filter_rows(lambda f: btn(("✓ " if f==m[3] else "")+BOT_FILTER_LABEL[f],f"a:bots:0:{f}"))
        back=f"a:bots:{m[2]}:{m[3]}"
    else:
        links=[btn(("✓ " if f==m[3] else "")+FILTER_LABEL[f],f"a:ulist:0:{f}") for f in FILTERS]
        rows=[links[:2],links[2:]]
        back=f"a:ulist:{m[2]}:{m[3]}"
    await show(cb,"<b>Фильтры</b> · выберите один вариант",ikb(*rows,[btn("← К списку",back),btn("🏠 Панель","a:main")]))
    await cb.answer()


def _bot_where(flt: str) -> tuple[str, list]:
    if flt == "deleted":
        return "WHERE deleted=1", []
    if flt in TEMPLATE_FILTERS:
        return "WHERE deleted=0 AND template=?", [flt]
    if flt in ("running", "stopped", "error"):
        return "WHERE deleted=0 AND status=?", [flt]
    return "WHERE deleted=0", []

@router.callback_query(F.data == "a:bots")
@router.callback_query(F.data.startswith("a:bots:"))
async def bots(cb: CallbackQuery, ctx: Ctx) -> None:
    raw = (cb.data or "").split(":")
    # a:bots  | a:bots:page  | a:bots:page:filter
    if len(raw) > 4:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    page = 0
    flt = "all"
    if len(raw) >= 3:
        if not re.fullmatch(r"[0-9]{1,6}", raw[2]):
            await cb.answer("Кнопка устарела", show_alert=True)
            return
        page = int(raw[2])
    if len(raw) == 4:
        if raw[3] not in BOT_FILTERS:
            await cb.answer("Кнопка устарела", show_alert=True)
            return
        flt = raw[3]
    where, args = _bot_where(flt)
    total = ctx.db.scalar(f"SELECT COUNT(*) FROM bots {where}", *args) or 0
    pages = max(1, -(-total // PAGE))
    page = min(page, pages - 1)
    rows = ctx.db.all(f"SELECT id,template,username,status FROM bots {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                      *args, PAGE, page * PAGE)
    def _bot_btn(b):
        label = (f"ID {b['id']} {status_icon(b['status'])} @{b['username']} "
                 f"· {_users_label(ctx, b['id'])} 👤 | {templates.info(b['template']).title}")
        return [btn(label, f"a:bot:{b['id']}")]
    kb = [_bot_btn(b) for b in rows] if flt != "deleted" else []
    def _page_cb(p):
        return f"a:bots:{p}" if flt == "all" else f"a:bots:{p}:{flt}"
    nav = pager(page, pages, _page_cb)
    kb += [nav] if nav else []
    kb += [[btn("🔎 Найти бота","a:botfind"),btn("Фильтры",f"a:filter:bots:{page}:{flt}")],
           [btn("🗂 Фильтры CRM","crm:open:bots")],
           [btn("⬅️ Боты","a:g:bots"),btn("🏠 Панель","a:main")]]
    label = BOT_FILTER_LABEL.get(flt, flt)
    archive = ""
    if flt == "deleted":
        archive = "\n\n" + "\n".join(f"ID {b['id']} · @{html.escape(b['username'] or '—')} · "
                                      f"{html.escape(b['template'])}" for b in rows)
    await show(cb,
        f"🤖 <b>Боты</b> · {label} · страница {page + 1}/{pages}, всего {total}{archive}",
        ikb(*kb))
    await cb.answer()


def _problems_view(ctx: Ctx, page: int = 0, notice: str = "", selected: set[int] | None = None):
    """Текст и клавиатура раздела «Проблемные» (без ответа на callback)."""
    where = "WHERE deleted=0 AND status='error'"
    total = ctx.db.scalar(f"SELECT COUNT(*) FROM bots {where}") or 0
    pages = max(1, -(-total // PAGE))
    page = min(page, pages - 1)
    rows = ctx.db.all(
        f"SELECT * FROM bots {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        PAGE, page * PAGE,
    )
    lines = [
        "⚠️ <b>Проблемные боты</b> (статус error)",
        f"Страница {page + 1}/{pages}, всего {total}",
    ]
    selected = selected or set()
    kb_rows = []
    for b in rows:
        users_s = _users_label(ctx, b["id"])
        err = (b["last_error"] or "—")[:50]
        mark = "✅" if b["id"] in selected else "▫️"
        label = f"{mark} ID {b['id']} @{b['username'] or '—'} · {users_s} 👤"
        kb_rows.append([
            btn(label, f"a:bot:{b['id']}"),
            btn("Выбрать" if b["id"] not in selected else "Снять", f"a:problems:select:{b['id']}:{page}"),
        ])
        lines.append(f"ID {b['id']} · {html.escape(err)}")
    if not rows:
        lines.append("Проблемных ботов нет.")
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"a:problems:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("➡️", f"a:problems:{page + 1}"))
    if nav:
        kb_rows.append(nav)
    if total:
        kb_rows.append([
            btn("🔄 Перезапустить все error", "a:mass:restart_error", ButtonStyle.PRIMARY),
            btn("⏹ Остановить все error", "a:mass:stop_error", ButtonStyle.DANGER),
        ])
        kb_rows.append([
            btn("🗑 Удалить все error", "a:mass:del_error_ask", ButtonStyle.DANGER),
            btn("📤 Экспорт списка", "a:problems:export"),
        ])
    if selected:
        kb_rows.append([
            btn(f"🔄 Перезапустить выбранные ({len(selected)})", "a:problems:mass:restart", ButtonStyle.PRIMARY),
            btn(f"⏹ Остановить выбранные ({len(selected)})", "a:problems:mass:stop", ButtonStyle.DANGER),
        ])
        kb_rows.append([
            btn(f"🗑 Удалить выбранные ({len(selected)})", "a:problems:mass:delete", ButtonStyle.DANGER),
            btn("Снять выбор", f"a:problems:clear:{page}"),
        ])
    kb_rows.append([btn("⬅️ Боты", "a:g:bots")])
    main = [f"Всего в ошибке: {total} · выбрано: {len(selected)}"]
    if notice:
        main.insert(0, notice)
    text = screen(
        "⚠️ Проблемные боты",
        *main,
        details_lines=lines[2:] if len(lines) > 2 else ["Нет проблемных ботов."],
        expandable=True,
    )
    return text, ikb(*kb_rows)


EXPORT_LIMIT = 200
EXPORT_CHUNK = 3500


def _export_line(text: str) -> str:
    return html.escape(text.replace("\r", " ").replace("\n", " "), quote=False)


def _problems_export_messages(ctx: Ctx) -> list[str]:
    """Все error-боты (до EXPORT_LIMIT) как <pre>-сообщения; длинный список делится по строкам, без обрезки."""
    where = "WHERE deleted=0 AND status='error'"
    total = ctx.db.scalar(f"SELECT COUNT(*) FROM bots {where}") or 0
    rows = ctx.db.all(f"SELECT * FROM bots {where} ORDER BY id DESC LIMIT ?", EXPORT_LIMIT)
    lines = ["ID;username;users;error"]
    for b in rows:
        err = (b["last_error"] or "")[:100]
        lines.append(_export_line(f"{b['id']};{b['username'] or ''};{_users_label(ctx, b['id'])};{err}"))
    chunks: list[list[str]] = [[]]
    size = 0
    for line in lines:
        if len(line) > EXPORT_CHUNK:
            line = line[:EXPORT_CHUNK - 1] + "…"
        add = len(line) + (1 if chunks[-1] else 0)
        if chunks[-1] and size + add > EXPORT_CHUNK:
            chunks.append([line])
            size = len(line)
        else:
            chunks[-1].append(line)
            size += add
    msgs = ["<pre>" + "\n".join(c) + "</pre>" for c in chunks]
    if total > len(rows):
        msgs[-1] += f"\nПоказаны первые {len(rows)} из {total} ботов в ошибке."
    return msgs


@router.callback_query(F.data == "a:problems:export")
async def problems_export(cb: CallbackQuery, ctx: Ctx) -> None:
    """Экспорт списка проблемных ботов отдельными сообщениями. Callback отвечается один раз."""
    total = ctx.db.scalar("SELECT COUNT(*) FROM bots WHERE deleted=0 AND status='error'") or 0
    if not total:
        await cb.answer("Проблемных ботов нет")
        return
    await cb.answer("Экспорт отправлен")
    for msg in _problems_export_messages(ctx):
        await cb.message.answer(msg)


def _selection_hash(ids) -> str:
    """Короткий хэш состава выбора: подтверждение удаления привязано к точному набору ID."""
    return hashlib.sha256(",".join(str(i) for i in sorted(ids)).encode()).hexdigest()[:8]


def _prune_selection(ctx: Ctx, admin_id: int) -> set[int]:
    """Убирает из выбора админа ботов, которые уже не в error. Пустой выбор не хранится."""
    sel = ctx.admin_bot_selections.get(admin_id)
    if not sel:
        ctx.admin_bot_selections.pop(admin_id, None)
        return set()
    sel &= set(_error_bot_ids(ctx))
    if not sel:
        ctx.admin_bot_selections.pop(admin_id, None)
    return sel


def _admin_problems_view(ctx: Ctx, admin_id: int, page: int = 0, notice: str = ""):
    """«Проблемные» с актуальным выбором этого админа (устаревшие боты вычищены)."""
    return _problems_view(ctx, page, notice, _prune_selection(ctx, admin_id))


def _page_arg(raw: list[str], idx: int) -> int:
    return int(raw[idx]) if len(raw) > idx and re.fullmatch(r"[0-9]{1,6}", raw[idx]) else 0


@router.callback_query(F.data == "a:problems")
@router.callback_query(F.data.startswith("a:problems:"))
async def problems(cb: CallbackQuery, ctx: Ctx) -> None:
    """Раздел проблемных ботов: только error, выбор отдельных ботов + массовые действия."""
    raw = (cb.data or "").split(":")
    admin_id = cb.from_user.id
    sub = raw[2] if len(raw) > 2 else ""
    ctx.deletion_prompts.pop(admin_id, None)
    if sub == "select" and len(raw) >= 4 and raw[3].isdigit():
        page = _page_arg(raw, 4)
        _prune_selection(ctx, admin_id)
        selected = ctx.admin_bot_selections.setdefault(admin_id, set())
        bot_id = int(raw[3])
        if bot_id in selected:
            selected.discard(bot_id)
        elif ctx.db.scalar("SELECT 1 FROM bots WHERE id=? AND deleted=0 AND status='error'", bot_id):
            selected.add(bot_id)
        text, kb = _admin_problems_view(ctx, admin_id, page)
        await show(cb, text, kb)
        await cb.answer()
        return
    if sub == "clear":
        ctx.admin_bot_selections.pop(admin_id, None)
        text, kb = _admin_problems_view(ctx, admin_id, _page_arg(raw, 3))
        await show(cb, text, kb)
        await cb.answer()
        return
    if sub == "mass":
        action = raw[3] if len(raw) > 3 else ""
        if action not in {"restart", "stop", "delete", "delete_confirm"}:
            await cb.answer("Неизвестное действие", show_alert=True)
            return
        ids = sorted(_prune_selection(ctx, admin_id))
        if not ids:
            await cb.answer()
            text, kb = _admin_problems_view(ctx, admin_id, 0, "Выбранных ботов больше нет.")
            await show(cb, text, kb)
            return
        if action == "delete":
            await cb.answer()
            shown = ", ".join(str(i) for i in ids[:30]) + (f" и ещё {len(ids) - 30}" if len(ids) > 30 else "")
            lines = [f"Удалить выбранные боты: {len(ids)}?", f"ID: {shown}",
                     "Это необратимо: боты исчезнут из списков, файлы уйдут в корзину на сервере."]
            paid_n, paid_sum = _hosting_left(ctx, ids)
            if paid_n:
                lines.append(f"У {paid_n} из них есть остаток хостинга ({rub(paid_sum)}), он не возвращается.")
            kb = ikb([btn(f"✅ Да, удалить {len(ids)}", f"a:problems:mass:delete_confirm:{_selection_hash(ids)}",
                          ButtonStyle.DANGER)],
                     [btn("⬅️ Отмена", "a:problems")])
            await show(cb, screen("Удаление выбранных ботов", *lines), kb)
            return
        if action == "delete_confirm":
            confirmed = raw[4] if len(raw) > 4 else ""
            if confirmed != _selection_hash(ids):
                await cb.answer("Выбор изменился, откройте подтверждение заново", show_alert=True)
                return
            await cb.answer("Удаляю…")
            ok, failed = await _apply_to_bots("selected_delete_error", ids, ctx.delete_bot)
            ctx.admin_bot_selections.pop(admin_id, None)
            _audit(ctx, admin_id, "selected_delete_error", ok, failed)
            notice = f"Удалено: {ok}" + (f", {_failed_label(failed)}" if failed else "")
        else:
            await cb.answer("Выполняю…")
            fn = ctx.sup.restart if action == "restart" else ctx.sup.stop
            ok, failed = await _apply_to_bots(f"selected_{action}_error", ids, fn)
            ctx.admin_bot_selections.pop(admin_id, None)
            _audit(ctx, admin_id, f"selected_{action}_error", ok, failed)
            verb = "Перезапущено" if action == "restart" else "Остановлено"
            notice = f"{verb}: {ok}" + (f", {_failed_label(failed)}" if failed else "")
        text, kb = _admin_problems_view(ctx, admin_id, 0, notice)
        await show(cb, text, kb)
        return
    text, kb = _admin_problems_view(ctx, admin_id, _page_arg(raw, 2))
    await show(cb, text, kb)
    await cb.answer()


FAIL_SHOW = 10


def _failed_label(failed: list[int]) -> str:
    """«не удалось: 1, 2, 3 и ещё 5» — список id укорочен, чтобы не раздувать сообщение."""
    if not failed:
        return ""
    shown = ", ".join(str(i) for i in failed[:FAIL_SHOW])
    more = len(failed) - FAIL_SHOW
    return f"не удалось: {shown}" + (f" и ещё {more}" if more > 0 else "")


async def _apply_to_bots(action: str, ids: list[int], fn) -> tuple[int, list[int]]:
    """Применяет fn к каждому боту; сбои логируются и возвращаются списком id, цикл не прерывается."""
    ok = 0
    failed: list[int] = []
    for bot_id in ids:
        try:
            await fn(bot_id)
            ok += 1
        except Exception:  # noqa: BLE001
            log.exception("%s failed for bot %s", action, bot_id)
            failed.append(bot_id)
    return ok, failed


def _audit(ctx: Ctx, admin_id: int, action: str, ok: int, failed: list[int]) -> None:
    detail = f"ok={ok} failed={len(failed)}"
    if failed:
        detail += " ids=" + ",".join(str(i) for i in failed[:50])
    ctx.db.log_admin(admin_id, action, detail=detail)


def _error_bot_ids(ctx: Ctx) -> list[int]:
    return [r["id"] for r in ctx.db.all("SELECT id FROM bots WHERE deleted=0 AND status='error' ORDER BY id")]


def _hosting_left(ctx: Ctx, ids: list[int]) -> tuple[int, int]:
    """Сколько из ботов имеют положительный остаток хостинга и сколько там всего (в копейках)."""
    n = total = 0
    for bot_id in ids:
        b = ctx.db.bot(bot_id)
        if b is not None and b["hosting_balance"] > 0:
            n += 1
            total += b["hosting_balance"]
    return n, total


def _confirm_batch(ctx, uid, kind, ids):
    token = secrets.token_urlsafe(9)
    ctx.deletion_prompts[uid] = (kind, tuple(ids), token, time.monotonic() + 300)
    return token


def _consume_batch(ctx, uid, kind, ids, token):
    pending = ctx.deletion_prompts.pop(uid, None)
    return bool(pending and pending[:3] == (kind, tuple(ids), token) and time.monotonic() < pending[3])


@router.callback_query(F.data.startswith("a:mass:"))
async def mass_actions(cb: CallbackQuery, ctx: Ctx) -> None:
    """Массовые операции над error-ботами. Callback отвечается один раз, в начале."""
    parts = (cb.data or "").split(":")
    action = parts[2] if len(parts) > 2 else ""
    admin_id = cb.from_user.id
    if action in ("restart_error", "stop_error"):
        await cb.answer("Выполняю…")
        ids = _error_bot_ids(ctx)
        if action == "restart_error":
            ok, failed = await _apply_to_bots("mass_restart_error", ids, ctx.sup.restart)
            verb = "Перезапущено"
        else:
            ok, failed = await _apply_to_bots("mass_stop_error", ids, ctx.sup.stop)
            verb = "Остановлено"
        _audit(ctx, admin_id, f"mass_{action}", ok, failed)
        notice = f"{verb}: {ok}" + (f", {_failed_label(failed)}" if failed else "")
        text, kb = _admin_problems_view(ctx, admin_id, 0, notice)
        await show(cb, text, kb)
    elif action in ("del_error_ask", "del_error_yes"):
        ids = _error_bot_ids(ctx)
        total = len(ids)
        if action == "del_error_ask" or not _consume_batch(ctx, admin_id, "errors", ids, parts[-1]):
            await cb.answer()
            if not total:
                text, kb = _admin_problems_view(ctx, admin_id, 0, "Ботов в статусе error нет.")
                await show(cb, text, kb)
                return
            lines = [f"⚠️ Удалить все боты в статусе error: {total}?",
                     "Это необратимо: боты исчезнут из списков, файлы уйдут в корзину на сервере."]
            paid_n, paid_sum = _hosting_left(ctx, ids)
            lines.append("ID: " + ", ".join(map(str, ids[:30])) + (" …" if len(ids)>30 else ""))
            if paid_n:
                lines.append(f"У {paid_n} из них есть остаток хостинга ({rub(paid_sum)}), он не возвращается.")
            if action == "del_error_yes":
                lines.insert(0, "Список изменился или подтверждение устарело. Проверьте состав.")
            await show(cb, "\n".join(lines), ikb(
                [btn(f"✅ Да, удалить {total}", f"a:mass:del_error_yes:{_confirm_batch(ctx, admin_id, 'errors', ids)}",
                     ButtonStyle.DANGER)],
                [btn("⬅️ Отмена", "a:problems")],
            ))
            return
        await cb.answer("Удаляю…")
        ok, failed = await _apply_to_bots("mass_delete_error", ids, ctx.delete_bot)
        _audit(ctx, admin_id, "mass_delete_error", ok, failed)
        msg = f"🗑 Удалено ботов в error: {ok}"
        if failed:
            msg += f", {_failed_label(failed)}"
        await show(cb, msg, ikb([btn("⬅️ К проблемным", "a:problems")]))
    else:
        await cb.answer("Неизвестное действие", show_alert=True)


CLEANUP_LIMIT = 50
CLEANUP_AUTO_LIMIT = 20  # потолок автоочистки за один запуск
CLEANUP_AUTO_KEY = "cleanup_auto"
CLEANUP_LAST_RUN_KEY = "cleanup_last_run"


CLEANUP_INT_SETTINGS = {
    # key: (default, min, max)
    "cleanup_max_users": (1, 0, 1000),
    "cleanup_inactive_days": (30, 1, 3650),
}


def _cleanup_setting(ctx: Ctx, key: str) -> int:
    """Целочисленная настройка очистки; битое или вне диапазона значение — значение по умолчанию."""
    default, lo, hi = CLEANUP_INT_SETTINGS[key]
    raw = str(_kv(ctx, key, str(default))).strip()
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        return default
    value = int(raw)
    return value if lo <= value <= hi else default


def cleanup_auto_enabled(ctx: Ctx) -> bool:
    return (ctx.db.kv_get(CLEANUP_AUTO_KEY) or "0") == "1"


def _cleanup_candidates(ctx: Ctx, max_users: int | None = None, *, now_ts: int | None = None,
                        respect_inactive: bool = False) -> list[tuple]:
    """stopped/error боты, безопасные для удаления: ≤ max_users пользователей, без хостинга, VIP, продажи,
    ожидающих выводов и незавершённых выплат, без денег на балансах пользователей. Неизвестно — не кандидат.
    respect_inactive (автоочистка): дополнительно нужна неактивность дольше cleanup_inactive_days."""
    if max_users is None:
        max_users = _cleanup_setting(ctx, "cleanup_max_users")
    inactive_days = _cleanup_setting(ctx, "cleanup_inactive_days")
    inactive_before = (int(time.time()) if now_ts is None else int(now_ts)) - inactive_days * 86400
    rows = ctx.db.all(
        "SELECT id, username, status, hosting_balance, vip, sale_price, created_at FROM bots "
        "WHERE deleted=0 AND status IN ('stopped', 'error') AND vip=0 AND sale_price IS NULL "
        "AND hosting_balance<=0 ORDER BY id DESC LIMIT 200"
    )
    out = []
    for b in rows:
        bot_dir = ctx.sup.bot_dir(b["id"])
        users = child_users_for_card(bot_dir)
        if users is None or users > max_users:
            continue
        # fail-closed: None (bot.db не читается) тоже исключает бота
        if child_has_pending_withdrawals(bot_dir) is not False:
            continue
        if child_has_unfinished_payouts(bot_dir) is not False:
            continue
        if child_has_reserves(bot_dir) is not False or child_has_user_balances(bot_dir) is not False:
            continue
        if ctx.db.scalar("SELECT 1 FROM net_sources n JOIN ad_reports r ON r.id=n.report "
                         "WHERE n.bot=? AND n.paid IS NULL AND r.status='pending' LIMIT 1", b["id"]):
            continue
        if respect_inactive:
            activity = child_last_activity(bot_dir)
            created = int(b["created_at"] or 0)
            if activity is None and created <= 0:
                continue  # активность неизвестна и даты создания нет
            last_seen = activity if activity is not None else created
            if last_seen > inactive_before:
                continue
        out.append((b, users))
    return out


@router.callback_query(F.data == "a:cleanup")
@router.callback_query(F.data.startswith("a:cleanup:"))
async def cleanup(cb: CallbackQuery, ctx: Ctx) -> None:
    """Очистка: a:cleanup — предпросмотр, a:cleanup:ask — подтверждение, a:cleanup:yes:token — удаление."""
    parts = (cb.data or "").split(":")
    action = parts[2] if len(parts) > 2 else ""
    max_users = _cleanup_setting(ctx, "cleanup_max_users")
    candidates = _cleanup_candidates(ctx, max_users)
    total = len(candidates)
    batch = min(total, CLEANUP_LIMIT)
    ids = [b["id"] for b, _ in candidates[:batch]]
    uid = cb.from_user.id
    if not action:
        ctx.deletion_prompts.pop(uid, None)
    if action == "yes":
        if batch and _consume_batch(ctx, uid, "cleanup", ids, parts[-1]):
            await cb.answer("Удаляю…")
            ok, failed = await _apply_to_bots("cleanup", [b["id"] for b, _ in candidates[:batch]], ctx.delete_bot)
            _audit(ctx, cb.from_user.id, "cleanup_run", ok, failed)
            msg = f"🧹 Очистка выполнена. Удалено: {ok}"
            if failed:
                msg += f", {_failed_label(failed)}"
            await show(cb, msg, ikb([btn("⬅️ Обслуживание", "a:g:maintenance")]))
            return
        action = "ask"  # число изменилось или не указано — удалять нельзя, показываем подтверждение заново
    if action == "ask" and batch:
        await cb.answer()
        lines = [f"⚠️ Удалить {batch} ботов? Это необратимо.",
                 "Файлы уйдут в корзину на сервере, из списков боты исчезнут."]
        lines.append("ID: " + ", ".join(map(str, ids)))
        if parts[2]=="yes":
            lines.append("Список изменился или подтверждение устарело. Проверьте ID заново.")
        if total > batch:
            lines.append(f"Всего кандидатов {total}, за один раз удаляется до {CLEANUP_LIMIT}.")
        await show(cb, "\n".join(lines), ikb(
            [btn(f"✅ Да, удалить {batch}", f"a:cleanup:yes:{_confirm_batch(ctx, uid, 'cleanup', ids)}", ButtonStyle.DANGER)],
            [btn("⬅️ Отмена", "a:cleanup")],
        ))
        return
    lines = [f"ID {b['id']} @{html.escape(b['username'] or '—')} · {users} 👤 · {b['status']}" for b, users in candidates[:10]]
    if total > 10:
        lines.append(f"... и ещё {total - 10}")
    if not candidates:
        lines.append("Кандидатов нет.")
    text = screen(
        "🧹 Очистка ботов",
        f"Кандидатов: {total} (stopped/error, ≤{max_users} пользователей, хостинг ≤0)",
        "Исключены боты с активными чеками, резервами рекламы и ожидающими отчётами сети.",
        details_lines=lines,
        expandable=True,
    )
    kb = []
    if candidates:
        kb.append([btn(f"🗑 Удалить {batch}", "a:cleanup:ask", ButtonStyle.DANGER)])
    kb.append([btn("⬅️ Обслуживание", "a:g:maintenance")])
    await show(cb, text, ikb(*kb))
    await cb.answer()


@router.callback_query(F.data == "a:botfind")
async def bot_find(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Admin.bot_lookup)
    await cb.message.edit_text("🔎 Пришлите ID бота, ID владельца или @username:", reply_markup=cancel_kb("a:g:bots"))
    await cb.answer()


@router.message(Admin.bot_lookup, F.text)
async def bot_lookup(message: Message, state: FSMContext, ctx: Ctx) -> None:
    raw = message.text.strip()
    if re.fullmatch(r"[0-9]{1,18}", raw):
        found = ctx.db.scalar("SELECT id FROM bots WHERE id=? AND deleted=0", int(raw))
        if not found:
            owned = ctx.db.all(
                "SELECT id, username, status, template FROM bots "
                "WHERE owner_id=? AND deleted=0 ORDER BY id DESC LIMIT 15",
                int(raw),
            )
            if owned:
                await state.clear()
                kb = ikb(
                    *[[btn(f"ID {b['id']} @{b['username'] or '—'} · {_users_label(ctx, b['id'])} 👤",
                           f"a:bot:{b['id']}")] for b in owned],
                    [btn("⬅️ Боты", "a:bots")],
                )
                await message.answer(f"Боты владельца <code>{raw}</code> ({len(owned)}):", reply_markup=kb)
                return
    elif re.fullmatch(r"@?[A-Za-z0-9_]{1,64}", raw):
        found = ctx.db.scalar("SELECT id FROM bots WHERE deleted=0 AND username=? COLLATE NOCASE "
                              "ORDER BY id DESC LIMIT 1", raw.lstrip("@"))
    else:
        await message.answer("Введите ID бота, ID владельца или @username (или /cancel).")
        return
    view = bot_view(ctx, found, "") if found else None
    if not view:
        await message.answer("Бот не найден. Пришлите другой ID или @username (или /cancel).")
        return
    await state.clear()
    await message.answer(view[0], reply_markup=view[1])


def bot_view(ctx: Ctx, bot_id: int, action: str):
    b = ctx.db.bot(bot_id)
    if not b:
        return None
    users_s = _users_label(ctx, b["id"])
    text = (f"🤖 <b>Бот ID {b['id']}</b> @{html.escape(b['username'] or '')}\nВладелец: <code>{b['owner_id']}</code>\n"
            f"Шаблон: {templates.info(b['template']).title}\nСтатус: {STATUS_TEXT.get(b['status'], b['status'])}\n"
            f"Пользователей: {users_s}\n"
            f"Хостинг: {rub(b['hosting_balance'])}\nVIP: {'да' if b['vip'] else 'нет'}\n"
            f"Ошибка: {html.escape(b['last_error'] or '—')}")
    rows = [
        [btn("⚙️ Управление",f"a:manage:bot:{bot_id}")],
        [btn("👤 Владелец", f"a:user:{b['owner_id']}"), btn("🗂 CRM", f"crm:client:{b['owner_id']}")],
        [btn("📊 Начисления сетей", f"a:netfin:{current_month()}:{bot_id}")],
    ]
    if getattr(ctx, "unsub", None):
        rows.append([btn("🔗 Вебхуки отписок", f"a:wh:{bot_id}")])
    rows.append([btn("⬅️ Боты", "a:bots"), btn("🏠 Панель", "a:main")])
    kb = ikb(*rows)
    return text, kb


@router.callback_query(F.data == "a:whhub")
async def webhook_hub(cb: CallbackQuery, ctx: Ctx) -> None:
    from creator.handlers.webhooks import show_hub
    await show_hub(cb, ctx)


@router.callback_query(F.data.startswith("a:wh:"))
async def webhook_urls(cb: CallbackQuery, ctx: Ctx) -> None:
    from creator.handlers.webhooks import show_admin
    raw = cb.data.split(":")[-1]
    if not re.fullmatch(r"[0-9]{1,18}", raw):
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await show_admin(cb, ctx, int(raw))


@router.callback_query(F.data.startswith("a:bot:"))
async def bot_card(cb: CallbackQuery, ctx: Ctx, state: FSMContext) -> None:
    parts = cb.data.split(":")
    if len(parts)==5 and parts[3]=="del" and re.fullmatch(r"[A-Za-z0-9_-]{12}",parts[4]):
        token=parts.pop()
    else:
        token=None
    if len(parts) not in (3, 4) or not re.fullmatch(r"[0-9]{1,18}", parts[2]) \
            or (parts[3] if len(parts) > 3 else "") not in BOT_ACTIONS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    bot_id = int(parts[2])
    action = parts[3] if len(parts) > 3 else ""
    if action == "start":
        await ctx.sup.start(bot_id)
        ctx.db.log_admin(cb.from_user.id, "bot_start", target=str(bot_id))
    elif action == "stop":
        await ctx.sup.stop(bot_id)
        ctx.db.log_admin(cb.from_user.id, "bot_stop", target=str(bot_id))
    elif action in {"del","delask"}:
        row=ctx.db.bot(bot_id)
        if not row:
            return await cb.answer("Бот не найден",show_alert=True)
        ids=[bot_id,row["owner_id"]]
        if action=="delask" or not token:
            token=_confirm_batch(ctx,cb.from_user.id,"bot",ids)
            await show(cb,f"Удалить бота <b>№{bot_id}</b> владельца <code>{row['owner_id']}</code>? "
                         "Отменить удаление через меню нельзя.",
                       ikb([btn("🗑 Подтвердить удаление",f"a:bot:{bot_id}:del:{token}",ButtonStyle.DANGER)],
                           [btn("← Отмена",f"a:manage:bot:{bot_id}")]))
            return await cb.answer()
        if not _consume_batch(ctx,cb.from_user.id,"bot",ids,token):
            return await cb.answer("Подтверждение устарело",show_alert=True)
        try:
            await ctx.delete_bot(bot_id)
        except RuntimeBusy:
            await cb.answer("Команда управления не завершена. Проверьте worker перед удалением.", show_alert=True)
            return
        ctx.db.log_admin(cb.from_user.id, "bot_delete", target=str(bot_id))
        await cb.message.edit_text(f"🗑 Бот ID {bot_id} удалён.", reply_markup=ikb([btn("⬅️ Боты", "a:bots")]))
        await cb.answer()
        return
    view = bot_view(ctx, bot_id, action)
    if not view:
        await cb.answer("Не найден", show_alert=True)
        return
    stored = await state.get_data()
    catalog = stored.get("crm_catalog") or {}
    if catalog.get("kind") == "bots" and catalog.get("nonce"):
        back = f"crm:list:{catalog['nonce']}:{stored.get('crm_page', 0)}"
        view[1].inline_keyboard[-1] = [btn("← К результатам CRM", back), btn("🏠 Панель", "a:main")]
    await show(cb, view[0], view[1])
    await cb.answer()

LOG_FILTERS = ("all", "ban", "balance", "bot", "price", "broadcast", "finance", "access", "config", "crm", "ops")
LOG_LABELS = {"all": "все", "ban": "бан", "balance": "баланс", "bot": "боты", "price": "цены",
              "broadcast": "рассылки", "finance": "сверка", "access": "доступ", "config": "настройки", "crm": "CRM",
              "ops": "диагностика"}


def _log_where(flt: str) -> str:
    return {
        "ban": "WHERE action IN ('ban','unban')",
        "balance": "WHERE action='balance'",
        "bot": "WHERE action LIKE 'bot_%'",
        "price": "WHERE action='price'",
        "broadcast": "WHERE action LIKE 'broadcast%'",
        "finance": "WHERE action IN ('finance_cash','finance_import')",
        "access": "WHERE action='staff_access'",
        "config": "WHERE action='platform_config'",
        "crm": "WHERE action IN ('crm_stage','crm_orders','crm_note')",
        "ops": "WHERE action='ops_alerts'",
    }.get(flt, "")


@router.callback_query(F.data.startswith("a:alog:"))
async def admin_log(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) < 3 or not parts[2].isdigit():
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    page = int(parts[2])
    flt = parts[3] if len(parts) > 3 and parts[3] in LOG_FILTERS else "all"
    where = _log_where(flt)
    total = ctx.db.scalar(f"SELECT COUNT(*) FROM admin_actions {where}") or 0
    pages = max(1, -(-total // PAGE))
    page = max(0, min(page, pages - 1))
    rows = ctx.db.all(f"SELECT * FROM admin_actions {where} ORDER BY id DESC LIMIT ? OFFSET ?", PAGE, page * PAGE)
    lines = [f"📜 <b>Журнал</b> · {LOG_LABELS[flt]} · стр. {page + 1}/{pages} · всего {total}"]
    for r in rows:
        when = time.strftime("%m-%d %H:%M", time.localtime(r["created_at"]))
        action = html.escape(r["action"])
        target = html.escape(r["target"] or "")
        detail = html.escape((r["detail"] or "")[:100 if r["action"] == "staff_access" else 50])
        lines.append(f"{when} · <code>{r['admin_id']}</code> · {action} · {target} · {detail}")
    if not rows:
        lines.append("Пусто")
    nav = pager(page, pages, lambda n: f"a:alog:{n}:{flt}")
    filters = [btn(("✓ " if key == flt else "") + lbl, f"a:alog:0:{key}") for key, lbl in LOG_LABELS.items()]
    kb = ikb(*( [nav] if nav else [] ), filters[:3], filters[3:6], filters[6:9], filters[9:],
             [btn("⬅️ Система", "a:g:system"), btn("🏠 Панель", "a:main")])
    await show(cb, "\n".join(lines), kb)
    await cb.answer()


@router.callback_query(F.data.startswith("a:lave:"))
async def lavepay_summary(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) != 3 or not parts[2].isdigit():
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    page = int(parts[2])
    total = ctx.db.lavepay_shops_count()
    pages = max(1, -(-total // PAGE))
    page = max(0, min(page, pages - 1))
    rows = ctx.db.lavepay_shops_summary(limit=PAGE, offset=page * PAGE)
    lines = [f"💳 <b>Магазины LavePay</b> · стр. {page + 1}/{pages} · всего {total}"]
    lines.append("<i>Ключи не показываются. Выплаты отсюда не отправляются.</i>")
    for r in rows:
        lines.append(
            f"Бот {r['bot_id']} · владелец <code>{r['owner_id']}</code>\n"
            f"  {html.escape(str(r['merchant_name']))} · {html.escape(str(r['status']))} · "
            f"выплаты {'вкл' if r['payouts_enabled'] else 'выкл'} · баланс {html.escape(str(r['usdt_balance']))}"
        )
    if not rows:
        lines.append("Нет подключённых магазинов")
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"a:lave:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("➡️", f"a:lave:{page + 1}"))
    kb = ikb(*( [nav] if nav else [] ), [btn("⬅️ Финансы", "a:g:fin")])
    await show(cb, "\n".join(lines), kb)
    await cb.answer()


@router.callback_query(F.data == "a:news")
async def news_start(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Admin.news)
    await cb.message.edit_text(
        "📰 Пришлите новость.\n\n"
        "Она будет опубликована и в боте (всем пользователям), и в канале новостей.",
        reply_markup=cancel_kb("a:g:bc"),
    )
    await cb.answer()


@router.message(Admin.news)
async def news_preview(message: Message, state: FSMContext, ctx: Ctx) -> None:
    from creator.handlers.gate import channel_dest
    channel = channel_dest(ctx)
    await state.update_data(news_chat=message.chat.id, news_msg=message.message_id, news_channel=channel)
    where = "в бот и в канал" if channel else "только в бот (канал не настроен)"
    await message.answer(
        f"👁 Предпросмотр. Опубликовать {where}?",
        reply_markup=ikb(
            [btn("✅ Опубликовать", "a:newsgo")],
            [btn("❌ Отмена", "a:g:bc")],
        ),
    )


@router.callback_query(F.data == "a:newsgo")
async def news_send(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    data = await state.get_data()
    await state.clear()
    chat_id = data.get("news_chat")
    msg_id = data.get("news_msg")
    channel = data.get("news_channel")
    if not chat_id or not msg_id:
        await cb.answer("Сначала пришлите сообщение", show_alert=True)
        return
    await cb.answer()
    ch_ok = False
    if channel:
        try:
            await cb.bot.copy_message(channel, chat_id, msg_id)
            ch_ok = True
        except Exception as exc:  # noqa: BLE001
            await cb.message.answer(f"⚠️ Не удалось опубликовать в канал: {exc}")
    ids = ctx.db.all_user_ids()
    await cb.message.edit_text(f"🚀 Публикация: канал {'✅' if ch_ok else '—'}, бот — {len(ids)} чел.")

    async def run() -> None:
        ok = fail = 0
        for uid in ids:
            try:
                await cb.bot.copy_message(uid, chat_id, msg_id)
                ok += 1
            except Exception:  # noqa: BLE001
                fail += 1
            await asyncio.sleep(0.05)
        await cb.bot.send_message(
            cb.from_user.id,
            f"✅ Новость опубликована.\nКанал: {'да' if ch_ok else 'нет'}\nБот: {ok} доставлено, {fail} ошибок.",
        )

    asyncio.create_task(run())


@router.callback_query(F.data == "a:ideas")
async def admin_ideas(cb: CallbackQuery, ctx: Ctx) -> None:
    items = ctx.db.idea_list(15)
    if not items:
        await cb.answer("Идей пока нет", show_alert=True)
        return
    lines = ["💡 <b>Идеи пользователей</b>\n"]
    rows = []
    for it in items[:10]:
        lines.append(f"#{it['id']} · {it['votes']} · {it['status']}\n{html.escape(it['text'][:100])}")
        if it["status"] == "new":
            rows.append([btn(f"✅ Принять #{it['id']}", f"a:ideaok:{it['id']}")])
    rows.append([btn("⬅️ Контент", "a:g:bc")])
    await cb.message.edit_text("\n\n".join(lines), reply_markup=ikb(*rows))
    await cb.answer()


@router.callback_query(F.data.startswith("a:ideaok:"))
async def admin_idea_accept(cb: CallbackQuery, ctx: Ctx) -> None:
    iid = int(cb.data.split(":")[2])
    from creator.handlers.ideas import idea_reward_kop
    from creator.money import rub
    reward = idea_reward_kop(ctx)
    idea = ctx.db.idea_accept(iid, reward)
    if not idea:
        await cb.answer("Идея уже обработана", show_alert=True)
        return
    try:
        credited = f"На баланс начислено {rub(reward)}.\n" if reward else ""
        await cb.bot.send_message(
            idea["user_id"],
            f"🎉 Ваша идея #{iid} принята!\n{credited}Спасибо, что помогаете развивать конструктор!",
        )
    except Exception:  # noqa: BLE001
        pass
    await cb.answer("Идея принята, награда начислена")
    await admin_ideas(cb, ctx)


def _kv(ctx: Ctx, key: str, default: str = "") -> str:
    value = ctx.db.kv_get(key)
    return value if value not in (None, "") else default


def _mask_url(url: str) -> str:
    """Show a t.me link in admin UI but keep invite tokens out of logs."""
    return url or "—"


SETTING_LABELS = {
    "gate_channel_url": "ссылку на канал (https://t.me/имя или t.me/+…)",
    "gate_chat_url": "ссылку на чат (https://t.me/имя или t.me/+…)",
    "gate_channel_id": "числовой ID канала",
    "gate_chat_id": "числовой ID чата",
    "idea_reward_kop": "награду в ₽, например 50 (от 0 до 10 000)",
    "support_channel": "ссылку на канал в «Информации»",
    "support_chat": "ссылку на чат в «Информации»",
    "support_admin": "ссылку на администратора",
    "cleanup_max_users": "максимум пользователей для очистки, целое число от 0 до 1000 (например 1)",
    "cleanup_inactive_days": "дней неактивности для очистки, целое число от 1 до 3650 (например 30)",
}
URL_SETTING_KEYS = {
    "gate_channel_url", "gate_chat_url", "support_channel", "support_chat", "support_admin",
}
ID_SETTING_KEYS = {"gate_channel_id", "gate_chat_id"}
ALLOWED_SETTING_KEYS = URL_SETTING_KEYS | ID_SETTING_KEYS | {"idea_reward_kop"} | set(CLEANUP_INT_SETTINGS)


@router.callback_query(F.data == "a:set:gate")
async def set_gate(cb: CallbackQuery, ctx: Ctx) -> None:
    from creator.handlers.gate import gate_is_on
    enabled = gate_is_on(ctx)
    ch = _kv(ctx, "gate_channel_url", ctx.cfg.channel_url) or "—"
    chat = _kv(ctx, "gate_chat_url", ctx.cfg.chat_url) or "—"
    ch_id = _kv(ctx, "gate_channel_id", str(ctx.cfg.channel_chat_id or "") ) or "—"
    chat_id = _kv(ctx, "gate_chat_id", str(ctx.cfg.chat_chat_id or "") ) or "—"
    text = (
        "🔒 <b>Обязательная подписка</b>\n\n"
        f"Сейчас: {'включена' if enabled else 'выключена'}\n"
        f"Канал: <code>{html.escape(_mask_url(ch))}</code>\n"
        f"ID канала: <code>{html.escape(str(ch_id))}</code>\n"
        f"Чат: <code>{html.escape(_mask_url(chat))}</code>\n"
        f"ID чата: <code>{html.escape(str(chat_id))}</code>\n\n"
        "Для закрытой ссылки бот должен быть администратором, а ID задан здесь "
        "или пересылкой поста из канала/чата конструктору."
    )
    kb = ikb(
        [btn("🔄 Вкл/выкл", "a:set:gate_toggle")],
        [btn("📢 Ссылка канала", "a:set:in:gate_channel_url"),
         btn("🆔 ID канала", "a:set:in:gate_channel_id")],
        [btn("💬 Ссылка чата", "a:set:in:gate_chat_url"),
         btn("🆔 ID чата", "a:set:in:gate_chat_id")],
        [btn("⬅️ Назад", "a:g:settings")],
    )
    await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    await cb.answer()


@router.callback_query(F.data == "a:set:gate_toggle")
async def set_gate_toggle(cb: CallbackQuery, ctx: Ctx) -> None:
    from creator.handlers.gate import gate_is_on
    new = "0" if gate_is_on(ctx) else "1"
    ctx.db.kv_set("gate_enabled", new)
    ctx.db.log_admin(cb.from_user.id, "settings", target="gate_enabled", detail=f"new={new}")
    await set_gate(cb, ctx)


def _cleanup_settings_view(ctx: Ctx):
    max_users = _cleanup_setting(ctx, "cleanup_max_users")
    inactive = _cleanup_setting(ctx, "cleanup_inactive_days")
    auto = cleanup_auto_enabled(ctx)
    text = (
        "🧹 <b>Настройки очистки</b>\n\n"
        f"Автоочистка: <b>{'включена' if auto else 'выключена'}</b>\n"
        f"Макс. пользователей: <b>{max_users}</b>\n"
        f"Дней неактивности (для автоочистки): <b>{inactive}</b>\n\n"
        f"Кандидаты: stopped/error, ≤{max_users} пользователей, хостинг ≤ 0.\n"
        "Не удаляются: VIP, боты на продаже, с ожидающими выводами или выплатами, "
        "с деньгами на балансах пользователей, а при автоочистке и боты с активностью "
        f"за последние {inactive} дн. Если данные бота не читаются, он не удаляется."
    )
    kb = ikb(
        [btn("🔄 Автоочистка вкл/выкл", "a:set:cleanup_toggle")],
        [btn("✏️ Макс. пользователей", "a:set:in:cleanup_max_users")],
        [btn("✏️ Дней неактивности", "a:set:in:cleanup_inactive_days")],
        [btn("⬅️ Назад", "a:g:settings")],
    )
    return text, kb


@router.callback_query(F.data == "a:set:cleanup")
async def set_cleanup(cb: CallbackQuery, ctx: Ctx) -> None:
    text, kb = _cleanup_settings_view(ctx)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()


@router.callback_query(F.data == "a:set:cleanup_toggle")
async def set_cleanup_toggle(cb: CallbackQuery, ctx: Ctx) -> None:
    """Выключение сразу, включение только через экран подтверждения."""
    if cleanup_auto_enabled(ctx):
        ctx.db.kv_set(CLEANUP_AUTO_KEY, "0")
        ctx.db.log_admin(cb.from_user.id, "settings", target=CLEANUP_AUTO_KEY, detail="new=0")
        text, kb = _cleanup_settings_view(ctx)
        await cb.message.edit_text(text, reply_markup=kb)
        await cb.answer("Автоочистка выключена")
        return
    max_users = _cleanup_setting(ctx, "cleanup_max_users")
    inactive = _cleanup_setting(ctx, "cleanup_inactive_days")
    await cb.message.edit_text(
        "⚠️ <b>Включить автоочистку?</b>\n\n"
        "Раз в сутки (первый запуск через 24 часа) удаляются боты со статусом stopped или error, "
        f"у которых ≤{max_users} пользователей, хостинг ≤ 0 и нет активности {inactive} дн. "
        "Не удаляются VIP, боты на продаже, с ожидающими выводами или выплатами и с деньгами на балансах "
        f"пользователей. До {CLEANUP_AUTO_LIMIT} ботов за запуск, это необратимо. "
        "Файлы уходят в корзину на сервере. После каждого запуска админам придёт отчёт.",
        reply_markup=ikb(
            [btn("✅ Да, включить", "a:set:cleanup_confirm", ButtonStyle.DANGER)],
            [btn("⬅️ Отмена", "a:set:cleanup")],
        ),
    )
    await cb.answer()


@router.callback_query(F.data == "a:set:cleanup_confirm")
async def set_cleanup_confirm(cb: CallbackQuery, ctx: Ctx) -> None:
    if not cleanup_auto_enabled(ctx):  # повторное нажатие не сдвигает расписание
        ctx.db.kv_set(CLEANUP_LAST_RUN_KEY, str(int(time.time())))
        ctx.db.kv_set(CLEANUP_AUTO_KEY, "1")
        ctx.db.log_admin(cb.from_user.id, "settings", target=CLEANUP_AUTO_KEY, detail="new=1")
    text, kb = _cleanup_settings_view(ctx)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer("Автоочистка включена, первый запуск через 24 часа")


@router.callback_query(F.data == "a:set:reward")
async def set_reward(cb: CallbackQuery, ctx: Ctx) -> None:
    from creator.handlers.ideas import IDEA_REWARD_MAX_KOP, idea_reward_kop
    reward = idea_reward_kop(ctx)
    text = (
        "💡 <b>Награда за идеи</b>\n\n"
        f"Сейчас: <b>{rub(reward)}</b>\n"
        f"Можно поставить от 0 до {rub(IDEA_REWARD_MAX_KOP)}. "
        "Новости и начисление награды остаются включены."
    )
    kb = ikb(
        [btn("✏️ Изменить", "a:set:in:idea_reward_kop")],
        [btn("⬅️ Назад", "a:g:settings")],
    )
    await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    await cb.answer()


@router.callback_query(F.data.startswith("a:set:in:"))
async def set_prompt(cb: CallbackQuery, state: FSMContext) -> None:
    key = cb.data.removeprefix("a:set:in:")
    if key not in ALLOWED_SETTING_KEYS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.set_state(Admin.settings_input)
    await state.update_data(set_key=key)
    await cb.message.answer(
        f"Пришлите {SETTING_LABELS.get(key, key)}:",
        reply_markup=cancel_kb("a:g:settings"),
    )
    await cb.answer()


@router.message(Admin.settings_input)
async def set_save(message: Message, state: FSMContext, ctx: Ctx) -> None:
    from creator.config import support_url
    from creator.handlers.ideas import IDEA_REWARD_MAX_KOP
    data = await state.get_data()
    key = data.get("set_key")
    await state.clear()
    if key not in ALLOWED_SETTING_KEYS:
        await message.answer("Сессия устарела.")
        return
    raw = (message.text or "").strip()
    detail = "updated"
    if key in CLEANUP_INT_SETTINGS:
        _default, lo, hi = CLEANUP_INT_SETTINGS[key]
        if not re.fullmatch(r"[0-9]{1,9}", raw) or not lo <= int(raw) <= hi:
            await message.answer(f"Нужно целое число от {lo} до {hi}.")
            return
        stored = str(int(raw))
        detail = f"new={stored}"
    elif key == "idea_reward_kop":
        value = parse_rub(raw)
        if value is None or value < 0 or value > IDEA_REWARD_MAX_KOP:
            await message.answer(
                f"Нужна сумма в ₽ от 0 до {rub(IDEA_REWARD_MAX_KOP)}, например 50."
            )
            return
        stored = str(value)
        detail = f"new={value}"
    elif key in ID_SETTING_KEYS:
        if not raw.lstrip("-").isdigit():
            await message.answer("Нужно целое число (ID чата или канала).")
            return
        stored = str(int(raw))
        detail = f"new={stored}"
    elif key in URL_SETTING_KEYS:
        url = support_url(raw)
        if not url:
            await message.answer("Нужна ссылка вида https://t.me/имя или https://t.me/+…")
            return
        stored = url
        detail = "updated"
    else:
        await message.answer("Нельзя изменить это поле.")
        return
    ctx.db.kv_set(key, stored)
    ctx.db.log_admin(message.from_user.id, "settings", target=key, detail=detail)
    await message.answer("✅ Сохранено.", reply_markup=ikb([btn("⬅️ К настройкам", "a:g:settings")]))


@router.callback_query(F.data == "a:set:contacts")
async def set_contacts(cb: CallbackQuery, ctx: Ctx) -> None:
    ch = _kv(ctx, "support_channel", ctx.cfg.channel_url) or "—"
    chat = _kv(ctx, "support_chat", ctx.cfg.chat_url) or "—"
    admin = _kv(ctx, "support_admin", ctx.cfg.admin_url) or "—"
    text = (
        "📞 <b>Контакты поддержки</b>\n\n"
        f"Канал: <code>{html.escape(_mask_url(ch))}</code>\n"
        f"Чат: <code>{html.escape(_mask_url(chat))}</code>\n"
        f"Админ: <code>{html.escape(_mask_url(admin))}</code>\n\n"
        "Эти ссылки показываются в разделе «Информация»."
    )
    kb = ikb(
        [btn("📢 Канал", "a:set:in:support_channel")],
        [btn("💬 Чат", "a:set:in:support_chat")],
        [btn("👑 Админ", "a:set:in:support_admin")],
        [btn("⬅️ Назад", "a:g:settings")],
    )
    await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    await cb.answer()

@router.callback_query(F.data == "a:restartall")
async def restart_all_ask(cb: CallbackQuery, ctx: Ctx) -> None:
    n = len(ctx.db.bots_to_run())
    await cb.message.edit_text(
        f"🔄 Перезапустить все работающие боты ({n})?\n"
        "Они кратко отключатся и запустятся снова.",
        reply_markup=ikb(
            [btn("✅ Да, перезапустить", "a:restartall:yes")],
            [btn("⬅️ Отмена", "a:g:maintenance")],
        ),
    )
    await cb.answer()


@router.callback_query(F.data == "a:restartall:yes")
async def restart_all_go(cb: CallbackQuery, ctx: Ctx) -> None:
    await cb.answer("Перезапускаю…")
    n = await ctx.sup.restart_all()
    ctx.db.log_admin(cb.from_user.id, "restart_all", detail=f"n={n}")
    await cb.message.edit_text(
        f"🔄 Перезапущено ботов: {n}",
        reply_markup=ikb([btn("⬅️ Обслуживание", "a:g:maintenance")]),
    )


@router.callback_query(F.data.startswith("a:bl:"))
async def retired_network(cb: CallbackQuery) -> None:
    await cb.answer("Эта сеть отключена. История начислений сохранена.", show_alert=True)
