"""Private diagnostics views; monitoring is observation, never a repair command."""
from __future__ import annotations

import re
import time

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from creator import bot_broadcast as bcb
from creator import diagnostics as diag
from creator.handlers.access import private_admin
from creator.ops_monitor import JOBS
from creator.services import Ctx
from creator.ui import btn, ikb, screen, show

router = Router(name="diagnostics")
ROOT = "a:diag"
JOB_STATUS = {"unknown": "нет наблюдений", "idle": "ожидание настройки", "ok": "цикл завершён",
              "busy": "выполняется", "error": "ошибки в цикле", "stale": "давно нет завершения",
              "stopped": "фоновая задача завершилась"}
SOCKET_STATUS = {"unknown": "нет наблюдений", "unverified": "файл есть, запуск не наблюдался",
                 "started": "запуск отмечен, владелец и права 0600", "missing": "файл отсутствует",
                 "unsafe": "неверный тип, владелец или права", "unreadable": "не удалось проверить"}
KEY_STATUS = {"set": "задан", "unset": "не задан", "error": "ошибка чтения"}
FLEET_FILTERS = {"missing": "Ждут запуска", "unexpected": "Запуск не запрошен", "recorded_missing": "running без процесса"}


def _age(seconds: int | None) -> str:
    if seconds is None:
        return "нет данных"
    if seconds < 60:
        return f"{seconds} с назад"
    if seconds < 3600:
        return f"{seconds // 60} мин назад"
    if seconds < 86400:
        return f"{seconds // 3600} ч назад"
    return f"{seconds // 86400} дн. назад"


def _back():
    return [btn("⬅️ Диагностика", ROOT), btn("🏠 Панель", "a:main")]


def home_view(ctx: Ctx):
    jobs = ctx.ops.snapshot()
    fleet = diag.fleet(ctx.db, ctx.sup)
    queue = diag.runtime_queue(ctx.db)
    issues = diag.issues(jobs, diag.sockets(ctx.cfg, ctx.ops), queue)
    enabled = diag.alert_enabled(ctx.db)
    text = screen("🩺 Центр диагностики",
                  f"Локальные признаки проблем: <b>{len(issues)}</b>",
                  f"Боты по супервизору: {fleet.live} · желаемый запуск: {fleet.desired} · ошибок в БД: {fleet.errors}",
                  f"Ждут запуска: {len(fleet.missing)} · очередь: {queue.pending}",
                  f"Оповещения админам: {'включены' if enabled else 'выключены'}",
                  details_lines=list(issues.values()) or [
                      "В доступных наблюдениях признаков проблем нет; возможны неизвестные состояния."],
                  expandable=True)
    text += "\n\n<i>Локальные наблюдения, не проверка ответа Telegram и не гарантия доступности внешних сетей.</i>"
    return text, ikb([btn("⚙️ Фоновые циклы", ROOT + ":jobs", ButtonStyle.PRIMARY),
                      btn("🔌 Интеграции", ROOT + ":providers")],
                     [btn("🤖 Сверка ботов", ROOT + ":fleet"), btn("📋 Очередь", ROOT + ":queue:0")],
                     [btn("🔔 Оповещения", ROOT + ":alerts"), btn("📜 Журнал", "a:alog:0:ops")],
                     [btn("🛡 Финансовый контроль", "a:obligations"), btn("🔄 Обновить", ROOT)],
                     [btn("⬅️ Система", "a:g:system"), btn("🏠 Панель", "a:main")])


def jobs_view(ctx: Ctx):
    lines = []
    for job in ctx.ops.snapshot():
        icon = "⚠️" if job.state in {"stale", "error", "stopped"} else "•"
        lines.append(f"{icon} <b>{JOBS[job.key][0]}</b> · {JOB_STATUS[job.state]}\n"
                     f"Последнее завершение: {_age(job.last_age)}; без замеченных ошибок: {_age(job.success_age)}"
                     + (f"; ошибок: {job.failures}" if job.failures else ""))
    return screen("⚙️ Фоновые циклы", "Наблюдения с момента запуска креатора.",
                  "Порог задержки: 5 мин, для хостинга 30 мин.",
                  details_lines=lines, expandable=True) + (
                      "\n\n<i>Завершённый цикл может не содержать операций. Внутренние ошибки, "
                      "которые старый код скрывает, не учитываются. Это не сверка денег.</i>"), ikb(
        [btn("🔄 Обновить", ROOT + ":jobs")], _back())


def providers_view(ctx: Ctx):
    lines = []
    for provider in diag.providers(ctx.db, ctx.cfg, ctx.ops):
        keys = "; ".join(f"{name}: {KEY_STATUS[value]}" for name, value in provider.keys)
        observation = provider.observation
        observed = "нет наблюдений"
        if observation is not None:
            outcome = "ответ получен" if observation.outcome == "ok" else "ошибка вызова/обработки"
            observed = f"{outcome}, {_age(observation.age)}"
        lines.append(f"<b>{diag.PROVIDER_LABELS[provider.key]}</b>\n{keys}\n"
                     + (f"Одобрено подключений: {provider.approved}\n" if provider.approved is not None else "")
                     + f"Последний наблюдавшийся запрос: {observed}")
    market = ctx.db.kv_get("exchange:ads:open") == "1"
    network = ctx.db.kv_get("exchange:net:active") == "1"
    sites = ctx.db.scalar("SELECT count(*) FROM net_sites")
    op = ctx.db.scalar("SELECT count(*) FROM op_sites")
    lines += ["<b>Сеть Креатора</b>",
              f"Биржа: {'открыта' if market else 'пауза'} · сеть: {'включена' if network else 'выключена'}",
              f"Подключено площадок: {sites} · включили ОП: {op}"]
    lines += ["", "<b>Локальные прокси</b>"]
    lines += [f"{key}: {SOCKET_STATUS[value]}" for key, value in diag.sockets(ctx.cfg, ctx.ops).items()]
    lines += ["", "<b>Платежи и вебхуки</b>",
              f"LavePay API: {KEY_STATUS[diag.key_state(ctx.cfg, 'lavepay')]}",
              f"LavePay webhook: {'запуск отмечен' if 'lavepay_webhook' in ctx.ops.listeners else 'нет отметки запуска'}",
              f"Вебхуки отписок: {'запуск отмечен' if 'unsubscribe_webhook' in ctx.ops.listeners else 'нет отметки запуска'}"]
    return screen("🔌 Интеграции", "Ключи: только статус. Прокси: тип файла, владелец и права.",
                  details_lines=lines, expandable=True) + (
        "\n\n<i>Результат последнего вызова не означает, что все ключи работают. "
        "TGrass/PiarFlow — спонсоры, MGRAM — рассылки. "
        "Нет активного теста сети, проверки HTTP-доступности вебхука или фактических выплат.</i>"), ikb(
        [btn("🔑 Ключи интеграций", "ik:home"), btn("📡 Источники ОП", "src:home")],
        [btn("Биржа", "ad:settings"), btn("Сеть и ОП", "net:admin")],
        [btn("🔄 Обновить", ROOT + ":providers")], _back())


def fleet_view(ctx: Ctx):
    fleet = diag.fleet(ctx.db, ctx.sup)
    mode = "общий worker (кэш задач)" if ctx.sup.shared else "отдельные процессы"
    freshness = f" · последний снимок: {_age(ctx.sup.shared_status_age())}" if ctx.sup.shared else ""
    return screen("🤖 Сверка ботов", f"Режим: {mode}{freshness}",
                  f"В БД running: {fleet.recorded_running} · по супервизору: {fleet.live}",
                  f"Желаемый запуск: {fleet.desired} · перезапускаются в БД: {fleet.restarting}",
                  details_lines=[f"Желаемый запуск без процесса/задачи: {len(fleet.missing)}",
                                 f"Процесс/задача без желаемого запуска: {len(fleet.unexpected)}",
                                 f"Статус running без процесса/задачи: {len(fleet.recorded_missing)}",
                                 "Переходные состояния возможны при запуске/остановке. Автоматического запуска нет."]), ikb(
        *[[btn(label, f"{ROOT}:fleet:{key}:0")] for key, label in FLEET_FILTERS.items()],
        [btn("🎯 Внимание", "a:attention"), btn("⚠️ Проблемные", "a:problems")], _back())


def _nav(prefix: str, page: int, pages: int):
    return ([btn("⬅️", f"{prefix}:{page - 1}")] if page else []) + (
        [btn("➡️", f"{prefix}:{page + 1}")] if page + 1 < pages else [])


def fleet_page_view(ctx: Ctx, key: str, page: int):
    fleet = diag.fleet(ctx.db, ctx.sup)
    data = diag.id_page(getattr(fleet, key), page)
    buttons = [[btn(f"Бот ID {bid}", f"a:bot:{bid}")] for bid in data.ids]
    text = screen(f"🤖 {FLEET_FILTERS[key]}", f"Страница {data.page + 1}/{data.pages} · всего {data.total}",
                  "Показаны ID из локального снимка. Список обновляется при каждом открытии.")
    return text, ikb(*buttons, _nav(f"{ROOT}:fleet:{key}", data.page, data.pages),
                     [btn("⬅️ Сверка ботов", ROOT + ":fleet")])


def queue_view(ctx: Ctx, page: int):
    queue = diag.runtime_queue(ctx.db)
    rows, page, pages, total = diag.pending_page(ctx.db, page)
    now = int(time.time())
    lines = [f"#{r['id']} · бот {r['bot_id']} · {'запуск' if r['action'] == 'start' else 'настройки'} · "
             f"{_age(max(0, now - r['created_at']))}" for r in rows]
    return screen("📋 Очередь запуска и настроек", f"Ожидают: {queue.pending} (запуск {queue.start}, настройки {queue.sync})",
                  f"Старейшая запись: {_age(queue.oldest_age)} · стр. {page + 1}/{pages} · всего {total}",
                  "Повтор выполняется существующим фоновым циклом; очередь здесь не изменяется.",
                  details_lines=lines or ["Очередь пуста."]), ikb(
        _nav(ROOT + ":queue", page, pages), [btn("🔄 Обновить", f"{ROOT}:queue:{page}")], _back())


def alerts_view(ctx: Ctx):
    enabled = diag.alert_enabled(ctx.db)
    text = screen("🔔 Операционные оповещения", f"Состояние: <b>{'включены' if enabled else 'выключены'}</b>",
                  "Только текущим главным администраторам, не клиентам и не сотрудникам.",
                  "Два последовательных наблюдения (опрос раз в минуту); повтор устойчивого сбоя через 6 часов.",
                  details_lines=["Отправляются только фиксированные названия проблем, без ключей и сумм.",
                                 "После перезапуска интервалы начинают отсчитываться заново.",
                                 "Для доставки администратор должен иметь личный чат с ботом."])
    return text, ikb([btn("Отключить" if enabled else "Включить оповещения",
                          ROOT + (":alerts:off" if enabled else ":alerts:on"),
                          ButtonStyle.PRIMARY)], _back())


@router.callback_query(F.data == ROOT)
@router.callback_query(F.data.startswith(ROOT + ":"))
async def callbacks(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    data = cb.data or ""
    # Navigating away cancels any in-progress legacy admin/financial confirmation.
    ctx.discard_pending_secrets(cb.from_user.id)
    bcb.clear_payload(cb.from_user.id)
    await state.clear()
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    if data == ROOT:
        view = home_view(ctx)
    elif data == ROOT + ":jobs":
        view = jobs_view(ctx)
    elif data == ROOT + ":providers":
        view = providers_view(ctx)
    elif data == ROOT + ":fleet":
        view = fleet_view(ctx)
    elif match := re.fullmatch(r"a:diag:fleet:(missing|unexpected|recorded_missing):([0-9]{1,9})", data):
        view = fleet_page_view(ctx, match[1], int(match[2]))
    elif match := re.fullmatch(r"a:diag:queue:([0-9]{1,9})", data):
        view = queue_view(ctx, int(match[1]))
    elif data == ROOT + ":alerts":
        view = alerts_view(ctx)
    elif data in {ROOT + ":alerts:on", ROOT + ":alerts:off"}:
        if not private_admin(cb, ctx):
            await cb.answer("Нет доступа", show_alert=True)
            return
        diag.set_alerts(ctx.db, ctx.cfg, cb.from_user.id, data.endswith(":on"))
        view = alerts_view(ctx)
    else:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await show(cb, *view)
    await cb.answer()
