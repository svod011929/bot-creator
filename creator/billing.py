"""Ежесуточное списание за хостинг и опциональная автоочистка."""
from __future__ import annotations

import asyncio
import html
import logging
import time

from creator.handlers.admin import (
    CLEANUP_AUTO_LIMIT,
    CLEANUP_LAST_RUN_KEY,
    _apply_to_bots,
    _audit,
    _cleanup_candidates,
    _cleanup_setting,
    _failed_label,
    cleanup_auto_enabled,
)
from creator.money import rub
from creator.services import Ctx

log = logging.getLogger("billing")

CHECK_EVERY = 600
CLEANUP_INTERVAL = 86400  # автоочистка раз в сутки
REPORT_SHOW = 15


async def charge_once(ctx: Ctx, notify) -> None:
    day_price = ctx.price("HOSTING_DAY_PRICE")
    for outcome in ctx.db.charge_due_bots(day_price):
        b = outcome.bot
        log.info(
            "hosting charge bot=%s days=%s amount=%s left=%s ok=%s",
            b["id"], outcome.days, outcome.amount, outcome.left, outcome.ok,
        )
        if outcome.ok:
            if day_price and outcome.left < day_price * 2:
                await notify(b["owner_id"], f"⏳ На хостинге бота ID {b['id']} осталось {rub(outcome.left)} — "
                                            f"это меньше 2 дней. Пополните в карточке бота → «💳 Хостинг».")
        else:
            await ctx.sup.stop(b["id"])
            await notify(b["owner_id"], f"⛔ Бот ID {b['id']} остановлен: закончился баланс хостинга. "
                                        "Пополните хостинг и нажмите «▶️ Запустить».")
    ctx.db.cleanup_drafts()


def _cleanup_report(deleted: list, failed: list[int], total: int) -> str:
    lines = [f"🧹 Автоочистка: удалено {len(deleted)}" + (f", не удалось {len(failed)}" if failed else "")]
    for b, users in deleted[:REPORT_SHOW]:
        lines.append(f"ID {b['id']} @{html.escape(b['username'] or '—')} · {b['status']} · {users} 👤")
    if len(deleted) > REPORT_SHOW:
        lines.append(f"... и ещё {len(deleted) - REPORT_SHOW}")
    if failed:
        lines.append(_failed_label(failed).capitalize())
    if total > len(deleted) + len(failed):
        lines.append(f"Всего кандидатов {total}, за запуск удаляется до {CLEANUP_AUTO_LIMIT}.")
    lines.append("Отключить: Админ-панель → Настройки → Настройки очистки.")
    return "\n".join(lines)


async def maybe_cleanup(ctx: Ctx, notify, now: int | None = None) -> None:
    """Автоочистка: только если включена и прошли сутки с cleanup_last_run. Никогда не бросает исключений."""
    try:
        if not cleanup_auto_enabled(ctx):
            return
        now = int(time.time()) if now is None else now
        last = ctx.db.kv_get(CLEANUP_LAST_RUN_KEY)
        if not (last and last.isdigit()):
            ctx.db.kv_set(CLEANUP_LAST_RUN_KEY, str(now))  # нет отметки: отсчёт сутки с этого момента
            return
        if now - int(last) < CLEANUP_INTERVAL:
            return
        candidates = _cleanup_candidates(
            ctx,
            _cleanup_setting(ctx, "cleanup_max_users"),
            now_ts=now,
            respect_inactive=True,
        )
        batch = candidates[:CLEANUP_AUTO_LIMIT]
        ok, failed = 0, []
        try:
            if batch:
                ok, failed = await _apply_to_bots("auto_cleanup", [b["id"] for b, _ in batch], ctx.delete_bot)
                _audit(ctx, 0, "auto_cleanup", ok, failed)
        finally:
            ctx.db.kv_set(CLEANUP_LAST_RUN_KEY, str(now))
        if not batch:
            return
        failed_set = set(failed)
        deleted = [(b, u) for b, u in batch if b["id"] not in failed_set]
        report = _cleanup_report(deleted, failed, len(candidates))
        log.info("auto-cleanup ok=%s failed=%s candidates=%s", ok, len(failed), len(candidates))
        for admin_id in sorted(ctx.cfg.admin_ids):
            try:
                await notify(admin_id, report)
            except Exception:  # noqa: BLE001
                log.exception("auto-cleanup report to %s failed", admin_id)
    except Exception:  # noqa: BLE001
        ctx.ops.item_failed("billing")
        log.exception("auto-cleanup failed")


async def billing_loop(ctx: Ctx, notify) -> None:
    while True:
        with ctx.ops.cycle("billing"):
            try:
                await charge_once(ctx, notify)
            except Exception:  # noqa: BLE001
                ctx.ops.item_failed("billing")
                log.exception("billing failed")
            await maybe_cleanup(ctx, notify)
        await asyncio.sleep(CHECK_EVERY)
