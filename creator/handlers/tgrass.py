"""💸 Доп заработок: подключение дочерних ботов к TGrass (режим фабрики ботов)."""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Filter
from aiogram.types import CallbackQuery

from creator.db import day_start
from creator.handlers.access import private_admin
from creator.keyboards import btn, ikb, url_btn
from creator.money import rub
from creator.platform_config import PAUSED, PolicyError, allowed, submit_application
from creator.services import Ctx
from creator.sponsor_sources import MODES, default_mode
from creator.tgrass import TGrassError

log = logging.getLogger("tgrass.ui")

router = Router(name="tgrass_admin")

STATUS = {"pending": "⏳ заявка на рассмотрении", "approved": "✅ подключён", "rejected": "❌ заявка отклонена",
          "disabled": "⛔ отключён администратором"}
MODE = {"relay": "📡 Трансляция спонсоров креатора", "factory": "🏭 Фабрика (свой бот в сети)"}


class IsAdminAndEnabled(Filter):
    async def __call__(self, event, ctx: Ctx) -> bool:
        return ctx.tgrass is not None and private_admin(event, ctx)


router.callback_query.filter(IsAdminAndEnabled())


def admin_contact_btn(ctx: Ctx):
    if ctx.cfg.admin_url:
        return url_btn("💬 Связаться с админом", ctx.cfg.admin_url)
    return btn("💬 Связаться с админом", "info:admin")


# ---------- владелец бота ----------
def owner_screen(ctx: Ctx, b):
    from creator.earnings_status import owner_screen as render
    return render(ctx, b, "tgr")


def app_text(ctx: Ctx, t) -> str:
    owner = ctx.db.user(t["owner_id"])
    who = (f"@{html.escape(owner['username'])}" if owner and owner["username"]
           else html.escape(owner["full_name"] or "") if owner else "")
    users = ctx.tgrass.users(t["bot_id"])
    text = (f"💸 <b>Заявка TGrass</b>: бот ID {t['bot_id']} @{html.escape(t['username'] or '—')}\n"
            f"Владелец: <code>{t['owner_id']}</code> {who}\n"
            f"Пользователей: {users} (на момент заявки {t['users_at_apply']})")
    if t["error"]:
        text += "\n⚠️ Записана ошибка подключения; причина не проверена."
    return text


def app_kb(bot_id: int, ctx: Ctx):
    default = default_mode(ctx.db, "tgrass")
    return ikb([btn(f"✅ Одобрить · {MODES[default]}", f"tg:{default}:{bot_id}")],
               [btn(MODES[k], f"tg:{k}:{bot_id}") for k in MODES if k != default],
               [btn("⚙️ Настроить", "src:tg:view"), btn("❌ Отклонить", f"tg:no:{bot_id}")])


async def owner_apply(cb: CallbackQuery, ctx: Ctx, b, mode: str | None = None) -> None:
    """Подача заявки. mode из старых кнопок tgmod игнорируется — способ выбирает администратор."""
    if mode is not None and mode not in ("relay", "factory"):
        await cb.answer("Устаревшая кнопка. Откройте «💸 Доп заработок» снова.", show_alert=True)
        return
    if not allowed(ctx.db, "tgrass", b["template"]):
        await cb.answer(PAUSED, show_alert=True)
        return
    svc = ctx.tgrass
    users, need = svc.users(b["id"]), svc.min_users()
    if users < need:
        await cb.answer(f"Нужно минимум {need} пользователей в боте, сейчас {users}.", show_alert=True)
        return
    try:
        accepted = submit_application(ctx.db, "tgrass", b["id"], cb.from_user.id, users)
    except PolicyError as exc:
        await cb.answer(str(exc), show_alert=True)
        return
    if not accepted:
        await cb.answer("Заявка уже подана или бот уже подключён.", show_alert=True)
        return
    await cb.answer("✅ Заявка отправлена администратору", show_alert=True)
    t = next((x for x in ctx.db.tgrass_list("pending") if x["bot_id"] == b["id"]), None)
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


@router.callback_query(F.data.startswith("tg:"))
async def decide(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) != 3 or not re.fullmatch(r"[1-9][0-9]{0,17}", parts[2]):
        await cb.answer("Откройте заявку заново", show_alert=True)
        return
    _, action, raw = parts
    bot_id = int(raw)
    t = ctx.db.tgrass(bot_id)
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
            await ctx.tgrass.approve(bot_id, cb.from_user.id, None if action == "ok" else action)
        except (TGrassError, LookupError):
            await cb.message.answer("Подключение не подтверждено. Проверьте ключи и статус заявки. "
                                    "При сбое фабрики проверьте также кабинет сети.",
                                    reply_markup=ikb([btn("⚙️ Настроить TGrass", "src:tg:view")],
                                                     [btn("📥 Заявки", "a:tgl:pending")]))
            return
        reward = rub(ctx.tgrass.reward())
        t2 = ctx.db.tgrass(bot_id)
        mode = (t2["mode"] if t2 and "mode" in t2.keys() and t2["mode"] else "factory")
        extra = ""
        if t2 and t2["error"] and str(t2["error"]).startswith("factory→relay"):
            extra = "\n⚠️ Фабрика не удалась — записано подключение через источник креатора."
        await _edit(cb, f"✅ Бот ID {bot_id} @{html.escape(b['username'] or '')} подключён к TGrass "
                        f"[{MODE.get(mode, mode)}].{extra}",
                    ikb([btn("💸 TGrass", "a:tg")]))
        try:
            await cb.bot.send_message(b["owner_id"], f"✅ Бот ID {bot_id} подключён к TGrass! "
                                                     f"За каждую выполненную ОП вы получаете {reward} "
                                                     "на баланс конструктора. Статистика — в карточке бота → "
                                                     "«💸 Доп заработок».")
        except Exception:  # noqa: BLE001
            pass
        return
    elif action == "no":
        if not await ctx.tgrass.reject(bot_id, cb.from_user.id):
            await cb.answer(f"Уже обработано: {STATUS.get(t['status'], t['status'])}", show_alert=True)
            return
        await _edit(cb, f"❌ Заявка бота ID {bot_id} отклонена.", ikb([btn("💸 TGrass", "a:tg")]))
        try:
            await cb.bot.send_message(b["owner_id"], f"❌ Заявка на подключение бота ID {bot_id} к TGrass отклонена.")
        except Exception:  # noqa: BLE001
            pass
    elif action == "off":
        if not await ctx.tgrass.disable(bot_id, cb.from_user.id):
            await cb.answer("Бот не подключён", show_alert=True)
            return
        await cb.answer("⛔ ОП TGrass в боте отключена")
        await bot_card(cb, ctx, bot_id)
        try:
            await cb.bot.send_message(b["owner_id"], f"⛔ Администратор отключил TGrass в боте ID {bot_id}.")
        except Exception:  # noqa: BLE001
            pass
        return
    await cb.answer()


@router.callback_query(F.data == "a:tg")
async def tg_main(cb: CallbackQuery, ctx: Ctx) -> None:
    pending = ctx.db.tgrass_list("pending")
    approved = ctx.db.tgrass_list("approved")
    disabled = ctx.db.tgrass_list("disabled")
    ops = ctx.db.scalar("SELECT COUNT(*) FROM tgrass_ops") or 0
    paid = ctx.db.scalar("SELECT COALESCE(SUM(reward_kop),0) FROM tgrass_ops") or 0
    text = ("💸 <b>TGrass — Доп заработок</b>\n\n"
            f"⏳ Заявок: {len(pending)}\n✅ Подключено ботов: {len(approved)}\n⛔ Отключено: {len(disabled)}\n"
            f"📊 ОП всего: {ops}, выплачено владельцам: {rub(paid)}\n\n"
            f"Награда за ОП: {rub(ctx.tgrass.reward())}, минимум пользователей: "
            f"{ctx.tgrass.min_users()} (меняется в «💰 Цены»)")
    await _edit(cb, text, ikb([btn("🏭 Фабрика и трансляция", "src:tg:view")],
                              [btn(f"⏳ Заявки ({len(pending)})", "a:tgl:pending")],
                              [btn(f"✅ Подключённые ({len(approved)})", "a:tgl:approved")],
                              [btn(f"⛔ Отключённые ({len(disabled)})", "a:tgl:disabled")] if disabled else [],
                              [btn("⬅️ Подключения", "a:g:providers")]))
    await cb.answer()


PAGE = 10

@router.callback_query(F.data.startswith("a:tgl:"))
async def tg_list(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = cb.data.split(":")
    if len(parts) < 3:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    status = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    rows = ctx.db.tgrass_list(status)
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
                nav.append(btn("⬅️", f"a:tgl:pending:{page - 1}"))
            if page < pages - 1:
                nav.append(btn("➡️", f"a:tgl:pending:{page + 1}"))
            await cb.message.answer(f"Стр. {page + 1}/{pages}", reply_markup=ikb(nav, [btn("⬅️ Назад", "a:tg")]))
        return
    slice_ = rows[page * PAGE:(page + 1) * PAGE]
    kb = [[btn(f"ID {t['bot_id']} @{t['username'] or '—'} | ОП {ctx.db.tgrass_stats(t['bot_id'])[0]}",
               f"a:tgb:{t['bot_id']}")] for t in slice_]
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"a:tgl:{status}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("➡️", f"a:tgl:{status}:{page + 1}"))
    if nav:
        kb.append(nav)
    kb.append([btn("⬅️ Назад", "a:tg")])
    await _edit(cb, f"{STATUS.get(status, status).capitalize()}: {total} · стр. {page + 1}/{pages}", ikb(*kb))
    await cb.answer()


async def bot_card(cb: CallbackQuery, ctx: Ctx, bot_id: int) -> None:
    t = ctx.db.tgrass(bot_id)
    b = ctx.db.bot(bot_id)
    if not t or not b:
        await cb.answer("Не найден", show_alert=True)
        return
    total, earned = ctx.db.tgrass_stats(bot_id)
    today, _ = ctx.db.tgrass_stats(bot_id, day_start())
    mode = t["mode"] if "mode" in t.keys() and t["mode"] else "factory"
    lines = [f"💸 <b>TGrass: бот ID {bot_id}</b> @{html.escape(b['username'] or '—')}",
             f"Владелец: <code>{b['owner_id']}</code>", f"Статус: {STATUS.get(t['status'], t['status'])}",
             f"Эффект. режим: {MODE.get(mode, mode)}",
             f"Пользователей: {ctx.tgrass.users(bot_id)}",
             f"ОП: {total} (сегодня {today}), выплачено владельцу: {rub(earned)}"]
    if mode == "factory" and t["api_key"] and t["status"] == "approved":
        try:
            bal = await ctx.tgrass.client.balance(t["api_key"])
            st = await ctx.tgrass.client.statistics(t["api_key"])
            lines.append(f"TGrass: баланс {bal}, сегодня (UTC) подписок {st.get('subs_count', 0)}, "
                         f"отписок {st.get('unsubs_count', 0)}, доход {st.get('income', 0)}")
        except TGrassError:
            lines.append("TGrass: не удалось получить корректный баланс или статистику.")
    if t["error"]:
        lines.append("⚠️ Записана ошибка подключения; причина не проверена.")
    kb = []
    if mode == "factory" and t["api_key"] and t["status"] == "approved":
        kb.append([btn("📊 7 дней", f"a:tgs:{bot_id}:7"), btn("📊 30 дней", f"a:tgs:{bot_id}:30")])
    if t["status"] == "approved":
        kb.append([btn("⛔ Отключить ОП в боте", f"tg:off:{bot_id}")])
    elif t["status"] == "pending":
        kb.extend(app_kb(bot_id, ctx).inline_keyboard)
    elif t["status"] == "disabled":
        kb.append([btn("✅ Включить", f"tg:ok:{bot_id}")])
    kb.append([btn("⬅️ Назад", "a:tg")])
    await _edit(cb, "\n".join(lines), ikb(*kb))


@router.callback_query(F.data.startswith("a:tgb:"))
async def tg_bot(cb: CallbackQuery, ctx: Ctx) -> None:
    await bot_card(cb, ctx, int(cb.data.split(":")[2]))
    await cb.answer()


@router.callback_query(F.data.regexp(r"^a:tgs:[1-9][0-9]{0,17}:(7|30)$"))
async def tg_statistics(cb: CallbackQuery, ctx: Ctx) -> None:
    match = re.fullmatch(r"a:tgs:([1-9][0-9]{0,17}):(7|30)", cb.data or "")
    if match is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    bot_id, days = map(int, match.groups())
    t, b = ctx.db.tgrass(bot_id), ctx.db.bot(bot_id)
    if not t or not b or b["deleted"] or t["status"] != "approved" or t["mode"] != "factory" or not t["api_key"]:
        await cb.answer("Статистика недоступна", show_alert=True)
        return
    await cb.answer()
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=days - 1)
    lines = [f"📊 <b>TGrass · {days} дней</b>", f"{start} — {end} (UTC)"]
    try:
        rows = await ctx.tgrass.client.statistics_range(t["api_key"], start.isoformat(), end.isoformat())
        lines += [f"Подписки: {sum(row['subs_count'] for row in rows)}",
                  f"Аннулировано: {sum(row['unsubs_count'] for row in rows)}",
                  f"Доход по данным сети: {sum(row['income'] for row in rows):f}",
                  "Сумма в единицах API TGrass, не баланс владельца и не подтверждённая выплата."]
    except TGrassError:
        lines.append("Сеть не вернула корректную статистику за период. Попробуйте позже.")
    await _edit(cb, "\n".join(lines), ikb([btn("7 дней", f"a:tgs:{bot_id}:7"), btn("30 дней", f"a:tgs:{bot_id}:30")],
                                           [btn("⬅️ К боту", f"a:tgb:{bot_id}")]))
