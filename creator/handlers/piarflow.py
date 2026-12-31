"""💸 Доп заработок: подключение дочерних ботов к PiarFlow (Factory API, продажа трафика)."""
from __future__ import annotations

import html
import logging
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Filter
from aiogram.types import CallbackQuery

from creator.db import day_start
from creator.handlers.access import private_admin
from creator.keyboards import btn, ikb
from creator.money import rub
from creator.piarflow import PiarFlowError
from creator.platform_config import PAUSED, PolicyError, allowed, submit_application
from creator.services import Ctx
from creator.sponsor_sources import MODES, default_mode

log = logging.getLogger("piarflow.ui")

router = Router(name="piarflow_admin")

STATUS = {"pending": "⏳ заявка на рассмотрении", "approved": "✅ подключён", "rejected": "❌ заявка отклонена",
          "disabled": "⛔ отключён администратором"}
MODE = {"relay": "📡 Трансляция спонсоров креатора", "factory": "🏭 Фабрика (свой бот в сети)"}


class IsAdminAndEnabled(Filter):
    async def __call__(self, event, ctx: Ctx) -> bool:
        return ctx.piarflow is not None and private_admin(event, ctx)


router.callback_query.filter(IsAdminAndEnabled())


# ---------- владелец бота ----------
def hub_screen(ctx: Ctx, b):
    from creator.earnings_status import hub_screen as render
    return render(ctx, b)


def owner_screen(ctx: Ctx, b):
    from creator.earnings_status import owner_screen as render
    return render(ctx, b, "pf")


def app_text(ctx: Ctx, t) -> str:
    owner = ctx.db.user(t["owner_id"])
    who = (f"@{html.escape(owner['username'])}" if owner and owner["username"]
           else html.escape(owner["full_name"] or "") if owner else "")
    users = ctx.piarflow.users(t["bot_id"])
    text = (f"🚀 <b>Заявка PiarFlow</b>: бот ID {t['bot_id']} @{html.escape(t['username'] or '—')}\n"
            f"Владелец: <code>{t['owner_id']}</code> {who}\n"
            f"Пользователей: {users} (на момент заявки {t['users_at_apply']})")
    if t["error"]:
        text += "\n⚠️ Записана ошибка подключения; причина не проверена."
    return text


def app_kb(bot_id: int, ctx: Ctx):
    default = default_mode(ctx.db, "piarflow")
    return ikb([btn(f"✅ Одобрить · {MODES[default]}", f"pf:{default}:{bot_id}")],
               [btn(MODES[k], f"pf:{k}:{bot_id}") for k in MODES if k != default],
               [btn("⚙️ Настроить", "src:pf:view"), btn("❌ Отклонить", f"pf:no:{bot_id}")])


async def owner_apply(cb: CallbackQuery, ctx: Ctx, b, mode: str | None = None) -> None:
    """Подача заявки. mode из старых кнопок pfmod игнорируется — способ выбирает администратор."""
    if mode is not None and mode not in ("relay", "factory"):
        await cb.answer("Устаревшая кнопка. Откройте «💸 Доп заработок» снова.", show_alert=True)
        return
    if not allowed(ctx.db, "piarflow", b["template"]):
        await cb.answer(PAUSED, show_alert=True)
        return
    svc = ctx.piarflow
    users, need = svc.users(b["id"]), svc.min_users()
    if users < need:
        await cb.answer(f"Нужно минимум {need} пользователей в боте, сейчас {users}.", show_alert=True)
        return
    try:
        accepted = submit_application(ctx.db, "piarflow", b["id"], cb.from_user.id, users)
    except PolicyError as exc:
        await cb.answer(str(exc), show_alert=True)
        return
    if not accepted:
        await cb.answer("Заявка уже подана или бот уже подключён.", show_alert=True)
        return
    await cb.answer("✅ Заявка отправлена администратору", show_alert=True)
    t = next((x for x in ctx.db.pf_list("pending") if x["bot_id"] == b["id"]), None)
    if t is not None:
        for admin in ctx.cfg.admin_ids:
            try:
                await cb.bot.send_message(admin, app_text(ctx, t), reply_markup=app_kb(b["id"], ctx))
            except Exception as e:  # noqa: BLE001
                log.info("notify admin %s failed: %s", admin, e)
    text, kb = owner_screen(ctx, b)
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass


# ---------- админ ----------
async def _edit(cb: CallbackQuery, text: str, kb) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest:
        await cb.message.answer(text, reply_markup=kb, disable_web_page_preview=True)


@router.callback_query(F.data.startswith("pf:"))
async def decide(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) != 3 or not re.fullmatch(r"[1-9][0-9]{0,17}", parts[2]):
        await cb.answer("Откройте заявку заново", show_alert=True)
        return
    _, action, raw = parts
    bot_id = int(raw)
    t = ctx.db.pf(bot_id)
    b = ctx.db.bot(bot_id)
    if not t or not b:
        await cb.answer("Заявка не найдена", show_alert=True)
        return
    if action == "ok" or action in MODES:
        if t["status"] not in ("pending", "disabled"):
            await cb.answer(f"Уже обработано: {STATUS.get(t['status'], t['status'])}", show_alert=True)
            return
        if action in MODES and t["status"] != "pending":
            await cb.answer("Откройте актуальную карточку бота", show_alert=True)
            return
        await cb.answer("Подключаю…")
        try:
            await ctx.piarflow.approve(bot_id, cb.from_user.id, None if action == "ok" else action)
        except (PiarFlowError, LookupError):
            await cb.message.answer("Подключение не подтверждено. Проверьте ключи и статус заявки. "
                                    "При сбое фабрики проверьте также кабинет сети.",
                                    reply_markup=ikb([btn("⚙️ Настроить PiarFlow", "src:pf:view")],
                                                     [btn("📥 Заявки", "a:pfl:pending")]))
            return
        reward = rub(ctx.piarflow.reward())
        t2 = ctx.db.pf(bot_id)
        mode = (t2["mode"] if t2 and "mode" in t2.keys() and t2["mode"] else "factory")
        note = ("Трансляция спонсоров креатора (хаб)." if mode == "relay"
                else "Если PiarFlow отправит бота на модерацию, задания появятся после её прохождения.")
        extra = ""
        if t2 and t2["error"] and str(t2["error"]).startswith("factory→relay"):
            extra = "\n⚠️ Фабрика не удалась — записано подключение через источник креатора."
        await _edit(cb, f"✅ Бот ID {bot_id} @{html.escape(b['username'] or '')} подключён к PiarFlow "
                        f"[{MODE.get(mode, mode)}].\n{note}{extra}",
                    ikb([btn("🚀 PiarFlow", "a:pf")]))
        try:
            await cb.bot.send_message(b["owner_id"], f"✅ Бот ID {bot_id} подключён к PiarFlow! "
                                                     f"За каждое засчитанное задание вы получаете {reward} "
                                                     "на баланс конструктора. Статистика — в карточке бота → "
                                                     "«💸 Доп заработок».")
        except Exception:  # noqa: BLE001
            pass
        return
    elif action == "no":
        if not await ctx.piarflow.reject(bot_id, cb.from_user.id):
            await cb.answer(f"Уже обработано: {STATUS.get(t['status'], t['status'])}", show_alert=True)
            return
        await _edit(cb, f"❌ Заявка бота ID {bot_id} в PiarFlow отклонена.", ikb([btn("🚀 PiarFlow", "a:pf")]))
        try:
            await cb.bot.send_message(b["owner_id"], f"❌ Заявка на подключение бота ID {bot_id} к PiarFlow отклонена.")
        except Exception:  # noqa: BLE001
            pass
    elif action == "off":
        if not await ctx.piarflow.disable(bot_id, cb.from_user.id):
            await cb.answer("Бот не подключён", show_alert=True)
            return
        await cb.answer("⛔ Задания PiarFlow в боте отключены")
        await bot_card(cb, ctx, bot_id)
        try:
            await cb.bot.send_message(b["owner_id"], f"⛔ Администратор отключил PiarFlow в боте ID {bot_id}.")
        except Exception:  # noqa: BLE001
            pass
        return
    await cb.answer()


@router.callback_query(F.data == "a:pf")
async def pf_main(cb: CallbackQuery, ctx: Ctx) -> None:
    pending = ctx.db.pf_list("pending")
    approved = ctx.db.pf_list("approved")
    disabled = ctx.db.pf_list("disabled")
    ops = ctx.db.scalar("SELECT COUNT(*) FROM pf_ops") or 0
    paid = ctx.db.scalar("SELECT COALESCE(SUM(reward_kop),0) FROM pf_ops") or 0
    text = ("🚀 <b>PiarFlow — Доп заработок</b>\n\n"
            f"⏳ Заявок: {len(pending)}\n✅ Подключено ботов: {len(approved)}\n⛔ Отключено: {len(disabled)}\n"
            f"📊 Заданий всего: {ops}, выплачено владельцам: {rub(paid)}\n\n"
            f"Награда за задание: {rub(ctx.piarflow.reward())}, минимум пользователей: "
            f"{ctx.piarflow.min_users()} (меняется в «💰 Цены»)")
    try:
        bal = await ctx.piarflow.client.balance()
        b = bal.get("balance") or {}
        tot = bal.get("totals") or {}
        text += (f"\n\n💼 Аккаунт PiarFlow: заработано {b.get('earned', '—')} ₽, к выводу "
                 f"{b.get('available_to_withdraw', '—')} ₽, за всё время {tot.get('earned_all_time', '—')} ₽")
    except PiarFlowError:
        text += "\n\n⚠️ Баланс недоступен. Проверьте ключ аккаунта."
    await _edit(cb, text, ikb([btn("🏭 Фабрика и трансляция", "src:pf:view")],
                              [btn(f"⏳ Заявки ({len(pending)})", "a:pfl:pending")],
                              [btn(f"✅ Подключённые ({len(approved)})", "a:pfl:approved")],
                              [btn(f"⛔ Отключённые ({len(disabled)})", "a:pfl:disabled")] if disabled else [],
                              [btn("⬅️ Подключения", "a:g:providers")]))
    await cb.answer()


PAGE = 10

@router.callback_query(F.data.startswith("a:pfl:"))
async def pf_list(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) < 3:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    status = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    rows = ctx.db.pf_list(status)
    total = len(rows)
    pages = max(1, -(-total // PAGE))
    page = max(0, min(page, pages - 1))
    if status == "pending":
        if not rows:
            await cb.answer("Заявок нет", show_alert=True)
            return
        await cb.answer()
        slice_ = rows[page * PAGE:(page + 1) * PAGE]
        for t in slice_:
            await cb.message.answer(app_text(ctx, t), reply_markup=app_kb(t["bot_id"], ctx))
        if pages > 1:
            nav = []
            if page > 0:
                nav.append(btn("⬅️", f"a:pfl:pending:{page - 1}"))
            if page < pages - 1:
                nav.append(btn("➡️", f"a:pfl:pending:{page + 1}"))
            await cb.message.answer(f"Стр. {page + 1}/{pages}", reply_markup=ikb(nav, [btn("⬅️ Назад", "a:pf")]))
        return
    slice_ = rows[page * PAGE:(page + 1) * PAGE]
    kb = [[btn(f"ID {t['bot_id']} @{t['username'] or '—'} | заданий {ctx.db.pf_stats(t['bot_id'])[0]}",
               f"a:pfb:{t['bot_id']}")] for t in slice_]
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"a:pfl:{status}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("➡️", f"a:pfl:{status}:{page + 1}"))
    if nav:
        kb.append(nav)
    kb.append([btn("⬅️ Назад", "a:pf")])
    await _edit(cb, f"{STATUS.get(status, status).capitalize()}: {total} · стр. {page + 1}/{pages}", ikb(*kb))
    await cb.answer()


async def bot_card(cb: CallbackQuery, ctx: Ctx, bot_id: int) -> None:
    t = ctx.db.pf(bot_id)
    b = ctx.db.bot(bot_id)
    if not t or not b:
        await cb.answer("Не найден", show_alert=True)
        return
    total, earned = ctx.db.pf_stats(bot_id)
    today, _ = ctx.db.pf_stats(bot_id, day_start())
    mode = t["mode"] if "mode" in t.keys() and t["mode"] else "factory"
    lines = [f"🚀 <b>PiarFlow: бот ID {bot_id}</b> @{html.escape(b['username'] or '—')}",
             f"Владелец: <code>{b['owner_id']}</code>", f"Статус: {STATUS.get(t['status'], t['status'])}",
             f"Эффект. режим: {MODE.get(mode, mode)}",
             f"Пользователей: {ctx.piarflow.users(bot_id)}",
             f"Заданий: {total} (сегодня {today}), выплачено владельцу: {rub(earned)}"]
    if mode == "factory" and t["pf_bot_id"] and t["status"] == "approved":
        try:
            info = await ctx.piarflow.client.bot(t["pf_bot_id"])
            st = await ctx.piarflow.client.stats(t["pf_bot_id"])
            lines.append(f"PiarFlow: {'активен' if info.get('is_active') else 'не активен (модерация/выключен)'}, "
                         f"продано подписок {info.get('sold_subs', 0)}, не оплачено {info.get('not_counted', 0)}, "
                         f"заработок {info.get('earned', '0')} ₽; сегодня (МСК) {st.get('sold_subs', 0)} подписок, "
                         f"{st.get('earned', '0')} ₽")
        except PiarFlowError as e:
            lines.append(f"PiarFlow: не удалось получить статистику ({html.escape(e.message[:100])})")
    if t["error"]:
        lines.append("⚠️ Записана ошибка подключения; причина не проверена.")
    kb = []
    if t["status"] == "approved":
        kb.append([btn("⛔ Отключить задания в боте", f"pf:off:{bot_id}")])
    elif t["status"] == "pending":
        kb.extend(app_kb(bot_id, ctx).inline_keyboard)
    elif t["status"] == "disabled":
        kb.append([btn("✅ Включить", f"pf:ok:{bot_id}")])
    kb.append([btn("⬅️ Назад", "a:pf")])
    await _edit(cb, "\n".join(lines), ikb(*kb))


@router.callback_query(F.data.startswith("a:pfb:"))
async def pf_bot(cb: CallbackQuery, ctx: Ctx) -> None:
    await bot_card(cb, ctx, int(cb.data.split(":")[2]))
    await cb.answer()
