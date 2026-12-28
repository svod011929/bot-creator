"""Шаблон «Задания + проверка»: владелец создаёт задания, пользователи выполняют и получают награду после проверки."""
from __future__ import annotations

import html
import json
import re
import sqlite3

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

from child import ads
from child.db import fmt, now
from child.inline_nav import entry as inline_entry
from child.inline_nav import menu_callback
from child.money import as_minor, to_minor
from child.task_center import HISTORY, policy
from child.templates import Setting, TemplateInfo
from child.ui import btn, copy_btn, ikb, screen, show
from child.withdrawals import is_owner
from child.workspace import invite_text, local_submission_counts, private_chat, referral_link

INFO = TemplateInfo(
    key="microtasks",
    title="Задания + проверка",
    emoji="✅",
    price_key="PRICE_MICROTASKS",
    description="Владелец создаёт задания с разными типами доказательств. "
                "Пользователи выполняют их и получают награду после ручной или автоматической проверки. "
                "Есть очередь заявок, комментарии при отклонении и лимит активных заявок.",
    settings=[
        Setting("welcome", "Приветствие", "Выполняй задания и получай награду после проверки. "
                "Владелец рассматривает заявки вручную или настраивает авто-одобрение."),
        Setting("currency", "Валюта", "₽"),
        Setting("ref_reward", "Награда за друга", 5, "float"),
        Setting("min_withdraw", "Мин. вывод", 100, "float"),
        Setting("withdraw_details_prompt", "Текст запроса реквизитов", "Укажите номер карты или кошелька:"),
        Setting("required_channel", "Обязательный канал", "", "channel"),
        Setting("channel_url", "Ссылка на канал (для приватных)", "-"),
        Setting("max_pending", "Макс. активных заявок", 3, "int"),
        Setting("auto_reject_hours", "Авто-отклонение через (часов)", 48, "int"),
        Setting("tgrass_task_reward", "Награда за задание TGrass (0 — выкл.)", 0, "float"),
        Setting("tgrass_task_budget", "Общий бюджет заданий TGrass", 0, "float"),
    ],
    version=1,
    capabilities=("microtasks", "manual_review", "auto_approve"),
)

BTN_TASKS = "📋 Задания"
BTN_MY = "📄 Мои задания"
BTN_TOP = "🏆 Топ"
BTN_INVITE = "👥 Пригласить"
ADMIN_BUTTONS = [("📋 Задания", "mt:admin:tasks"), ("✅ Очередь", "mt:admin:queue:0"),
                 ("➕ Создать", "mt:create"), ("💎 TGrass", "mt:source")]


def prepare_db(db):
    ads.setup(db)


class TaskCreate(StatesGroup):
    title = State()
    description = State()
    reward = State()
    proof_types = State()
    approval = State()
    repeat = State()
    cooldown = State()
    preview = State()


class SubmitProof(StatesGroup):
    waiting = State()


def profile_extra(app, uid: int) -> str:
    counts = local_submission_counts(app.db, uid)
    return (
        "\n\n📋 <b>Мои задания · локальные</b>\n"
        f"На проверке: {counts['pending']} · одобрено: {counts['approved']} · отклонено: {counts['rejected']}"
    )


def admin_stats_extra(app) -> str:
    """Дополнительная статистика для бота заданий в панели владельца."""
    tasks = app.db.scalar("SELECT COUNT(*) FROM micro_tasks WHERE is_active=1") or 0
    total_tasks = app.db.scalar("SELECT COUNT(*) FROM micro_tasks WHERE id NOT IN (SELECT task_id FROM micro_archive)") or 0
    pending = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE status='pending'") or 0
    approved = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE status='approved'") or 0
    rejected = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE status='rejected'") or 0
    return (
        f"\n\n📋 <b>Задания</b>\n"
        f"Активных: {tasks} из {total_tasks}\n"
        f"Заявок: ⏳ {pending} на проверке · ✅ {approved} одобрено · ❌ {rejected} отклонено"
    )


def menu_rows(app) -> list[list[str]]:
    return [[BTN_TASKS, BTN_MY], [BTN_TOP, BTN_INVITE]]


def _can_do_task(app, uid: int, task) -> tuple[bool, str]:
    """Проверяет, может ли пользователь выполнить задание сейчас."""
    if task["repeat_mode"] == "once":
        if app.db.scalar("SELECT 1 FROM micro_submissions WHERE user_id=? AND task_id=? AND status='pending'",
                         uid, task["id"]):
            return False, "Отчёт уже на проверке."
        done = app.db.one(
            "SELECT 1 FROM micro_submissions WHERE user_id=? AND task_id=? AND status='approved'",
            uid, task["id"]
        )
        if done:
            return False, "Это задание можно выполнить только один раз."
    elif task["repeat_mode"] == "repeatable" and task["cooldown_hours"] > 0:
        last = app.db.one(
            "SELECT created_at FROM micro_submissions WHERE user_id=? AND task_id=? AND status='approved' "
            "ORDER BY id DESC LIMIT 1",
            uid, task["id"]
        )
        if last:
            elapsed = now() - last["created_at"]
            need = task["cooldown_hours"] * 3600
            if elapsed < need:
                left = (need - elapsed) // 60
                return False, f"Кулдаун: ещё примерно {left} мин."
    pending = app.db.scalar(
        "SELECT COUNT(*) FROM micro_submissions WHERE user_id=? AND status='pending'", uid
    ) or 0
    if app.db.one("SELECT 1 FROM sqlite_master WHERE name='ad_reports'"):
        pending += ads.pending(app.db, uid)
    if pending >= int(app.s.get("max_pending") or 3):
        return False, f"У вас уже {pending} активных заявок."
    return True, ""


_PROOF_LABELS = {"text": "текст", "photo": "фото", "link": "ссылка", "button": "кнопка"}


def _mgram_enabled(app) -> bool:
    return False  # Retired; legacy settings cannot re-enable tasks.


def _callback_int(data: str, *, prefix: str) -> int | None:
    """Parse a non-negative callback id/page. Rejects junk that would crash int()."""
    raw = data[len(prefix):] if data.startswith(prefix) else ""
    if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _proof_types(task) -> list[str]:
    try:
        types = json.loads(task["proof_types"] or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(types, list):
        return []
    return [t for t in types if isinstance(t, str)]


def _submit_proof(app, uid: int, tid: int, proof: str) -> tuple[str | None, str, float | None]:
    """Insert a submission and, for auto-approve, credit in the same transaction.

    Returns (status, reason, reward). status is None when the user cannot submit.
    """
    with app.db.tx():
        task = app.db.one("SELECT * FROM micro_tasks WHERE id=? AND is_active=1", tid)
        if not task or not app.db.user(uid):
            return None, "Задание больше недоступно.", None
        ok, reason = _can_do_task(app, uid, task)
        if not ok:
            return None, reason, None
        status = "approved" if task["approval_mode"] == "auto" else "pending"
        try:
            reward = as_minor(task["reward"])
        except ValueError:
            return None, "Задание больше недоступно.", None
        if status == "approved" and reward < 0:
            return None, "Задание больше недоступно.", None
        ts = now()
        if status == "approved":
            app.db.exec(
                "INSERT INTO micro_submissions(user_id, task_id, proof, status, created_at, decided_at) "
                "VALUES(?,?,?,?,?,?)",
                uid, tid, proof, status, ts, ts,
            )
            if reward > 0:
                app.db.add_balance(uid, reward)
        else:
            app.db.exec(
                "INSERT INTO micro_submissions(user_id, task_id, proof, status, created_at) VALUES(?,?,?,?,?)",
                uid, tid, proof, status, ts,
            )
        return status, "", reward if status == "approved" else None


def _proof_types_label(types: list[str]) -> str:
    return ", ".join(_PROOF_LABELS.get(t, t) for t in types) or "—"


def _validate_proof(message: Message, allowed: list[str]) -> str | None:
    """Возвращает proof или None, если тип не подходит."""
    if "photo" in allowed and message.photo:
        return message.photo[-1].file_id
    text = (message.text or "").strip()
    if not text:
        return None
    if "link" in allowed and text.startswith(("http://", "https://")):
        return text[:2000]
    if "text" in allowed:
        return text[:2000]
    if "button" in allowed and text.lower() in {"выполнил", "готово", "done", "ok"}:
        return "button"
    return None


def build_router(app) -> Router:
    r = Router()

    @inline_entry(r, BTN_TASKS)
    @r.message(F.text == BTN_TASKS)
    async def tasks_list(message: Message) -> None:
        uid = message.from_user.id
        if not private_chat(message.chat.type, message.chat.id, uid):
            return await message.answer("Откройте задания в личном чате с ботом.")
        await combined(app, message, uid)

    def catalog(uid, page):
        limit = int(app.s.get("max_pending") or 3)
        busy = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE user_id=? AND status='pending'", uid)
        busy += ads.pending(app.db, uid)
        rows = [] if busy >= limit else app.db.all(
            """SELECT t.* FROM micro_tasks t WHERE t.is_active=1 AND NOT EXISTS (
               SELECT 1 FROM micro_submissions s WHERE s.task_id=t.id AND s.user_id=? AND
               ((s.status='pending' AND t.repeat_mode='once') OR (s.status='approved' AND
               (t.repeat_mode='once' OR (t.cooldown_hours>0 AND s.created_at+t.cooldown_hours*3600>?)))))
               ORDER BY t.id DESC LIMIT 7 OFFSET ?""", uid, now(), page * 6)
        lines = [f"На проверке: {busy} из {limit}"]
        kb = []
        if rows:
            lines.append("Выберите задание, чтобы увидеть условия и отправить отчёт.")
        elif busy >= limit:
            lines.append("Дождитесь проверки одного из отчётов.")
        else:
            lines.append("Сейчас нет доступных заданий от владельца.")
        for t in rows[:6]:
            title = t["title"][:42]
            reward = fmt(t["reward"])
            lines.append(f"• <b>{html.escape(title)}</b> · +{reward} {html.escape(str(app.currency)[:30])}"
                         f" · {_proof_types_label(_proof_types(t))}")
            kb.append([btn(f"{title[:28]} · +{reward}", f"mt:do:{t['id']}")])
        nav = []
        if page:
            nav.append(btn("← Назад", f"mt:list:{page-1}"))
        if len(rows) > 6:
            nav.append(btn("Далее →", f"mt:list:{page+1}"))
        if nav:
            kb.append(nav)
        if ads.enabled(app.db):
            kb.append([btn("📢 Задания рекламодателей", "ad:jobs:0")])
        kb.append([btn("🔄 Обновить", "mt:list:0"), btn(BTN_MY, menu_callback(BTN_MY))])
        kb.append([btn("🏠 Главная", menu_callback("🏠 Главная"))])
        return lines, kb

    app.manual_catalog = catalog
    from child.task_center_ui import combined

    @r.callback_query(F.data.startswith("mt:list:"), StateFilter(None))
    async def more(cb: CallbackQuery):
        page = _callback_int(cb.data, prefix="mt:list:")
        if page is None or page > 1000000 or not private_chat(cb.message.chat.type, cb.message.chat.id, cb.from_user.id):
            return await cb.answer("Откройте меню заново.")
        await cb.answer()
        await combined(app, cb, cb.from_user.id, page)

    @r.callback_query(F.data.startswith("mt:do:"))
    async def start_do(cb: CallbackQuery, state: FSMContext) -> None:
        tid = _callback_int(cb.data, prefix="mt:do:")
        if tid is None:
            await cb.answer("Задание недоступно", show_alert=True)
            return
        task = app.db.one("SELECT * FROM micro_tasks WHERE id=? AND is_active=1", tid)
        if not task:
            await cb.answer("Задание недоступно", show_alert=True)
            return
        ok, reason = _can_do_task(app, cb.from_user.id, task)
        if not ok:
            await cb.answer(reason, show_alert=True)
            return
        await state.set_state(SubmitProof.waiting)
        await state.update_data(task_id=tid)
        types = _proof_types(task)
        desc = (task["description"] or "").strip() if "description" in task.keys() else ""
        main = [
            f"Награда: {fmt(task['reward'])} {html.escape(str(app.s['currency']))}",
            f"Доказательства: {_proof_types_label(types)}",
        ]
        if task["repeat_mode"] == "once":
            main.append("Можно выполнить один раз.")
        elif task["repeat_mode"] == "repeatable":
            cd = task["cooldown_hours"]
            main.append("Повторяемое" + (f", кулдаун {cd} ч" if cd else ""))
        det = [html.escape(desc)] if desc else None
        text = screen(html.escape(task["title"]), *main, details_lines=det, expandable=bool(desc))
        if "button" in types:
            text += "\n\nПосле выполнения напишите «Готово». Для отмены — /cancel."
        else:
            text += "\n\nПришлите отчёт одним сообщением. Для отмены — /cancel."
        await cb.message.answer(text, reply_markup=ikb([btn("← К заданиям", "mt:leave")]))
        await cb.answer()

    @r.callback_query(F.data == "mt:leave", StateFilter(SubmitProof.waiting, None))
    async def leave(cb: CallbackQuery, state: FSMContext):
        if not private_chat(cb.message.chat.type, cb.message.chat.id, cb.from_user.id):
            return await cb.answer("Откройте личный чат.")
        await state.clear()
        await cb.answer()
        await combined(app, cb, cb.from_user.id)

    @r.message(SubmitProof.waiting)
    async def got_proof(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        tid = data.get("task_id")
        if not tid:
            await state.clear()
            return
        task = app.db.one("SELECT * FROM micro_tasks WHERE id=? AND is_active=1", tid)
        if not task:
            await state.clear()
            await message.answer("Задание больше недоступно.")
            return
        ok, reason = _can_do_task(app, message.from_user.id, task)
        if not ok:
            await state.clear()
            await message.answer(reason)
            return
        types = _proof_types(task)
        proof = _validate_proof(message, types)
        if not proof:
            await message.answer(f"Нужно доказательство одного из типов: {_proof_types_label(types)}")
            return
        uid = message.from_user.id
        if message.photo:
            proof = "photo:" + proof
        status, reason, reward = _submit_proof(app, uid, tid, proof)
        await state.clear()
        if status is None:
            await message.answer(reason)
            return
        links = ikb([btn("📋 К заданиям", "mt:list:0"), btn(BTN_MY, menu_callback(BTN_MY))])
        if status == "approved":
            await message.answer(f"Задание выполнено! Начислено {fmt(reward)} {html.escape(str(app.s['currency']))}.",
                                 reply_markup=links)
        else:
            await message.answer("Заявка отправлена на проверку.", reply_markup=links)
            # Уведомление владельцу
            try:
                await message.bot.send_message(
                    app.owner_id,
                    f"Новая заявка на задание «{html.escape(task['title'])}» от пользователя {uid}.",
                    reply_markup=ikb([btn("Проверить отчёты", "mt:admin:queue:0")]),
                )
            except Exception:
                pass

    @r.callback_query(F.data.startswith("mt:mgram:") | F.data.startswith("mt:mgramcheck:"))
    async def retired_mgram(cb: CallbackQuery) -> None:
        await cb.answer("Задания этой сети отключены.", show_alert=True)

    @inline_entry(r, BTN_MY)
    @r.message(F.text == BTN_MY)
    async def my_submissions(message: Message) -> None:
        if not private_chat(message.chat.type, message.chat.id, message.from_user.id):
            await message.answer("Откройте личный чат с ботом, чтобы посмотреть свои задания.")
            return
        rows = app.db.all(
            "SELECT s.*, t.title FROM micro_submissions s "
            "JOIN micro_tasks t ON t.id=s.task_id WHERE s.user_id=? ORDER BY s.id DESC LIMIT 15",
            message.from_user.id
        )
        links = [[btn("📋 К заданиям", "mt:list:0")]]
        if ads.enabled(app.db) or app.db.one("SELECT 1 FROM ad_reports WHERE worker=?", message.from_user.id):
            links.insert(0, [btn("📢 Мои отклики", "ad:history:0")])
        if app.task_center and not app.is_owner(message.from_user.id):
            links.insert(0, [btn("💎 История TGrass", HISTORY)])
        if not rows:
            await message.answer(screen("Мои задания", "Вы ещё не отправляли отчёты владельцу."), reply_markup=ikb(*links))
            return
        status_labels = {"pending": "⏳ На проверке", "approved": "✅ Одобрено", "rejected": "❌ Отклонено"}
        lines = []
        for s in rows:
            mark = status_labels.get(s["status"], "Статус неизвестен")
            line = f"{mark} · {html.escape(s['title'][:45])}"
            if s["comment"]:
                line += f"\n  Комментарий: {html.escape(s['comment'][:60])}"
            lines.append(line)
        await message.answer(screen("Мои задания", *lines), reply_markup=ikb(*links))

    @inline_entry(r, BTN_TOP)
    @r.message(F.text == BTN_TOP)
    async def top(message: Message) -> None:
        rows = app.db.all(
            "SELECT u.full_name, COUNT(*) cnt FROM micro_submissions s "
            "JOIN users u ON u.id=s.user_id WHERE s.status='approved' "
            "GROUP BY s.user_id ORDER BY cnt DESC LIMIT 10"
        )
        if not rows:
            await message.answer(screen("Топ по выполненным заданиям", "Пока пусто."))
            return
        lines = [f"{i}. {html.escape(row['full_name'] or '—')} — {row['cnt']}" for i, row in enumerate(rows, 1)]
        await message.answer(screen("Топ по выполненным заданиям", *lines))

    @inline_entry(r, BTN_INVITE)
    @r.message(F.text == BTN_INVITE)
    async def invite(message: Message) -> None:
        uid = message.from_user.id
        if not private_chat(message.chat.type, message.chat.id, uid):
            await message.answer("Откройте личный чат с ботом, чтобы получить ссылку.")
            return
        link = referral_link(app.username, uid)
        reward = to_minor(app.s.get("ref_reward", 0) or 0)
        text = invite_text(reward, app.currency, app.db.referrals(uid), link)
        kb = ikb([copy_btn("🔗 Копировать ссылку", link)]) if link else None
        await message.answer(text, reply_markup=kb, disable_web_page_preview=True)

    return r


def build_admin_router(app) -> Router:
    r = Router(name="microtasks-admin")
    from child.withdrawals import LiveOwnerFilter
    r.message.filter(F.chat.type == "private")
    r.callback_query.filter(F.message.chat.type == "private")
    r.message.filter(LiveOwnerFilter(app))
    r.callback_query.filter(LiveOwnerFilter(app))

    @r.callback_query(F.data == "mt:source")
    async def source(cb: CallbackQuery, state: FSMContext):
        await state.clear()
        if not is_owner(app, cb.from_user.id) or not private_chat(cb.message.chat.type, cb.message.chat.id, cb.from_user.id):
            return await cb.answer("Откройте личный чат владельца.")
        p = policy(app.s)
        center = app.task_center
        reasons = {
            "approval": "Подключите бота к TGrass в конструкторе и дождитесь одобрения.",
            "factory": "Для выдачи нужен режим Factory с отдельным ключом этого бота.",
            "key": "Проверьте индивидуальный ключ TGrass в конструкторе.",
            "shared": "Этот ключ используется другим ботом. Нужен отдельный ключ Factory.",
        }
        unit = html.escape(str(app.currency)[:40])
        lines = [f"За выполнение: <b>{fmt(p.reward)} {unit}</b>", f"Общий бюджет: <b>{fmt(p.budget)} {unit}</b>"]
        if not center:
            lines.append("🔴 " + reasons.get(app.cfg.get("task_center_reason"), "Проверьте подключение Factory в конструкторе."))
        else:
            spent = center.spent()
            left = max(0, p.budget - spent)
            lines.extend(["🟢 Подключение включено в конфигурации", f"Начислено и в резерве: {fmt(spent)} {unit}",
                          f"Остаток: {fmt(left)} {unit}"])
            if p.enabled:
                lines.append(f"Хватит ещё на {left // p.reward} выполнений." if left >= p.reward
                             else "🟠 Увеличьте бюджет или дождитесь освобождения резерва.")
        if not p.enabled:
            lines.append("🟠 Укажите положительную награду и бюджет не меньше награды в допустимых пределах.")
        lines.append("Пользователь открывает «📋 Задания». "
                     "Сеть подбирает предложения при открытии. Владелец их не получает.")
        await show(cb, screen("💎 TGrass · диагностика", *lines), ikb(
            [btn("Награда", "set:tgrass_task_reward"), btn("Бюджет", "set:tgrass_task_budget")],
            [btn("🔄 Обновить", "mt:source"), btn("← К заданиям", "mt:admin:tasks")]))
        await cb.answer()

    def task_page(tid):
        return app.db.scalar("SELECT COUNT(*) FROM micro_tasks WHERE id>? "
                             "AND id NOT IN (SELECT task_id FROM micro_archive)", tid) // 8

    def tasks_kb(page=0):
        total = app.db.scalar("SELECT COUNT(*) FROM micro_tasks WHERE id NOT IN (SELECT task_id FROM micro_archive)")
        page = min(page, max(0, (total - 1) // 8))
        rows = app.db.all("SELECT id, title, is_active FROM micro_tasks WHERE id NOT IN (SELECT task_id FROM micro_archive) "
                          "ORDER BY id DESC LIMIT 9 OFFSET ?", page * 8)
        kb = [[InlineKeyboardButton(text="➕ Создать задание", callback_data="mt:create")]]
        kb.append([btn("✅ На проверке", "mt:admin:queue:0"), btn("💎 TGrass", "mt:source")])
        for t in rows[:8]:
            mark = "🟢" if t["is_active"] else "⏸"
            kb.append([btn(f"{mark} {t['title'][:45]}", f"mt:view:{t['id']}")])
        nav = []
        if page:
            nav.append(btn("← Назад", f"mt:page:{page-1}"))
        if len(rows) > 8:
            nav.append(btn("Далее →", f"mt:page:{page+1}"))
        if nav:
            nav.insert(int(page > 0), btn(f"{page+1}/{(total+7)//8}", f"mt:page:{page}"))
            kb.append(nav)
        kb.append([btn("🗃 Удалённые", "mt:bin:0"), btn("🏠 Панель", "adm:main")])
        return ikb(*kb)

    @r.callback_query(F.data.startswith("mt:page:"))
    @r.callback_query(F.data == "mt:admin:tasks")
    async def admin_tasks(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        page = 0 if cb.data == "mt:admin:tasks" else _callback_int(cb.data, prefix="mt:page:")
        if page is None or page > 1000000 or not is_owner(app, cb.from_user.id):
            return await cb.answer("Откройте меню заново.")
        active = app.db.scalar("SELECT COUNT(*) FROM micro_tasks WHERE is_active=1")
        total = app.db.scalar("SELECT COUNT(*) FROM micro_tasks WHERE id NOT IN (SELECT task_id FROM micro_archive)")
        pending = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE status='pending'")
        text = screen("📋 Управление заданиями", f"🟢 Активны: {active}  ·  ⏸ На паузе: {total-active}",
                      f"Отчётов на проверке: <b>{pending}</b>", "Откройте задание для управления или проверьте TGrass.")
        await show(cb, text, tasks_kb(page))
        await cb.answer()

    @r.callback_query(F.data.startswith("mt:bin:"))
    async def archived(cb: CallbackQuery):
        page = _callback_int(cb.data, prefix="mt:bin:")
        if page is None or page > 1000000:
            return await cb.answer("Откройте список заново.")
        items = app.db.all("SELECT t.id,t.title FROM micro_archive a JOIN micro_tasks t ON t.id=a.task_id "
                           "ORDER BY a.archived_at DESC,t.id DESC LIMIT 9 OFFSET ?", page * 8)
        rows = [[btn("↩ " + t["title"][:42], f"mt:restore:{t['id']}")] for t in items[:8]]
        nav = [btn("←", f"mt:bin:{page-1}")] if page else []
        if len(items) > 8:
            nav.append(btn("→", f"mt:bin:{page+1}"))
        if nav:
            rows.append(nav)
        rows.append([btn("← Задания", "mt:admin:tasks")])
        await show(cb, screen("🗃 Удалённые", "Выберите задание для восстановления на паузе." if items else "Пусто."),
                   ikb(*rows))
        await cb.answer()

    @r.callback_query(F.data.regexp(r"^mt:(remove|delete|restore):[0-9]{1,18}$"))
    async def archive(cb: CallbackQuery):
        _, action, raw = cb.data.split(":")
        tid = int(raw)
        task = app.db.one("SELECT title FROM micro_tasks WHERE id=?", tid)
        if not task:
            return await cb.answer("Задание не найдено.")
        if action == "remove":
            await show(cb, screen("Удалить задание?", html.escape(task["title"]),
                                  "Задание исчезнет из каталога. Отчёты и начисления сохранятся."),
                       ikb([btn("🗑 Да, удалить", f"mt:delete:{tid}", style="danger")],
                           [btn("Отмена", f"mt:view:{tid}")]))
            return await cb.answer()
        with app.db.tx():
            if action == "restore":
                app.db.exec("DELETE FROM micro_archive WHERE task_id=?", tid)
            else:
                app.db.exec("UPDATE micro_tasks SET is_active=0 WHERE id=?", tid)
                app.db.exec("INSERT OR IGNORE INTO micro_archive VALUES(?,?)", tid, now())
        await cb.answer("Восстановлено на паузе" if action == "restore" else "Удалено")
        await show(cb, "📋 <b>Управление заданиями</b>", tasks_kb())

    @r.callback_query(F.data.startswith("mt:view:"))
    async def view_task(cb: CallbackQuery) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        tid = _callback_int(cb.data, prefix="mt:view:")
        if tid is None:
            await cb.answer("Задание недоступно", show_alert=True)
            return
        task = app.db.one("SELECT * FROM micro_tasks WHERE id=? AND id NOT IN (SELECT task_id FROM micro_archive)", tid)
        if not task:
            await cb.answer("Задание не найдено", show_alert=True)
            return
        desc = (task["description"] or "").strip() if "description" in task.keys() else ""
        types = _proof_types(task)
        main = [
            f"Награда: {fmt(task['reward'])} {html.escape(str(app.s['currency']))}",
            f"Статус: {'активно' if task['is_active'] else 'на паузе'}",
            f"Доказательства: {_proof_types_label(types)}",
            f"Повтор: {'один раз' if task['repeat_mode'] == 'once' else 'многократно'}" + (
                f" (кулдаун {task['cooldown_hours']} ч)" if task['repeat_mode'] == 'repeatable' else ""
            ),
        ]
        det = [html.escape(desc)] if desc else None
        text = screen(html.escape(task["title"]), *main, details_lines=det, expandable=bool(desc))
        kb = ikb(
            [btn(("⏸ Приостановить" if task["is_active"] else "▶️ Активировать"), f"mt:toggle:{tid}")],
            [btn("🗑 Удалить", f"mt:remove:{tid}")],
            [btn("⬅️ К списку", f"mt:page:{task_page(tid)}")],
        )
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data == "mt:create")
    async def start_create(cb: CallbackQuery, state: FSMContext) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        await state.clear()
        await state.set_state(TaskCreate.title)
        await cb.message.answer("1/6 · Как назвать задание?\nНапример, «Оставьте отзыв о магазине»",
                                reply_markup=ikb([btn("Отмена", "mt:cancel")]))
        await cb.answer()

    @r.message(TaskCreate.title)
    async def step_title(message: Message, state: FSMContext) -> None:
        if not (message.text or "").strip():
            return await message.answer("Напишите название текстом.")
        await state.update_data(title=message.text.strip()[:200])
        await state.set_state(TaskCreate.description)
        await message.answer("2/6 · Опишите условия и добавьте ссылку, если она нужна.",
                             reply_markup=ikb([btn("Пропустить", "mt:skip"), btn("Отмена", "mt:cancel")]))

    @r.callback_query(F.data == "mt:skip", StateFilter(TaskCreate.description))
    async def skip_desc(cb: CallbackQuery, state: FSMContext):
        await state.update_data(description="")
        await state.set_state(TaskCreate.reward)
        await cb.message.edit_text("3/6 · Сколько начислить за выполнение? Например, 1,50.",
                                   reply_markup=ikb([btn("Отмена", "mt:cancel")]))
        await cb.answer()

    @r.message(TaskCreate.description)
    async def step_desc(message: Message, state: FSMContext) -> None:
        if not message.text:
            return await message.answer("Введите описание текстом или нажмите «Пропустить».")
        desc = "" if message.text == "-" else message.text[:1000]
        await state.update_data(description=desc)
        await state.set_state(TaskCreate.reward)
        await message.answer("3/6 · Сколько начислить за выполнение? Например, 1,50.",
                             reply_markup=ikb([btn("Отмена", "mt:cancel")]))

    @r.message(TaskCreate.reward)
    async def step_reward(message: Message, state: FSMContext) -> None:
        try:
            reward = to_minor((message.text or "").replace(",", "."))
            if reward <= 0:
                raise ValueError
        except ValueError:
            await message.answer("Введите положительное число.")
            return
        await state.update_data(reward=reward)
        await state.set_state(TaskCreate.proof_types)
        await message.answer("4/6 · Что должен прислать пользователь?", reply_markup=ikb(
            [btn("📷 Фото", "mt:proof:photo"), btn("🔗 Ссылку", "mt:proof:link")],
            [btn("✍️ Текст", "mt:proof:text"), btn("«Готово»", "mt:proof:button")],
            [btn("Текст или фото", "mt:proof:text,photo"), btn("Отмена", "mt:cancel")]))

    @r.callback_query(F.data.startswith("mt:proof:"), StateFilter(TaskCreate.proof_types))
    async def proof_choice(cb: CallbackQuery, state: FSMContext):
        types = cb.data[9:].split(",")
        if not all(t in _PROOF_LABELS for t in types):
            return await cb.answer("Выберите формат из списка.")
        await state.update_data(proof_types=types)
        await state.set_state(TaskCreate.approval)
        await show(cb, *approval_prompt())
        await cb.answer()

    def approval_prompt():
        return ("5/6 · Кто проверяет отчёт?\nПри автоначислении бот проверяет только формат, "
                "содержание отчёта не проверяется.", ikb(
                    [btn("Проверю сам", "mt:appr:manual"), btn("Автоначисление", "mt:appr:auto")],
                    [btn("Отмена", "mt:cancel")]))

    @r.message(TaskCreate.proof_types)
    async def step_types(message: Message, state: FSMContext) -> None:
        allowed = {"text", "photo", "link", "button"}
        types = [t.strip() for t in (message.text or "").split(",") if t.strip() in allowed]
        if not types:
            await message.answer("Укажите хотя бы один тип из: text, photo, link, button")
            return
        await state.update_data(proof_types=types)
        await state.set_state(TaskCreate.approval)
        await message.answer(approval_prompt()[0], reply_markup=approval_prompt()[1])

    @r.callback_query(F.data.startswith("mt:appr:"), StateFilter(TaskCreate.approval))
    async def step_approval_btn(cb: CallbackQuery, state: FSMContext) -> None:
        mode = cb.data.split(":")[-1]
        if mode not in {"manual", "auto"}:
            await cb.answer()
            return
        await state.update_data(approval_mode=mode)
        await state.set_state(TaskCreate.repeat)
        await cb.message.edit_text(
            "6/6 · Сколько раз можно выполнять задание?",
            reply_markup=ikb(
                [btn("Один раз", "mt:rep:once"), btn("Много раз", "mt:rep:repeatable")],
                [btn("Отмена", "mt:cancel")],
            ),
        )
        await cb.answer()

    @r.message(TaskCreate.approval)
    async def step_approval(message: Message, state: FSMContext) -> None:
        mode = (message.text or "").strip().lower()
        if mode not in {"manual", "auto"}:
            await message.answer("Напишите manual или auto, либо используйте кнопки.")
            return
        await state.update_data(approval_mode=mode)
        await state.set_state(TaskCreate.repeat)
        await message.answer(
            "6/6 · Сколько раз можно выполнять задание?",
            reply_markup=ikb(
                [btn("Один раз", "mt:rep:once"), btn("Много раз", "mt:rep:repeatable")],
                [btn("Отмена", "mt:cancel")],
            ),
        )

    @r.callback_query(F.data.startswith("mt:rep:"), StateFilter(TaskCreate.repeat))
    async def step_repeat_btn(cb: CallbackQuery, state: FSMContext) -> None:
        mode = cb.data.split(":")[-1]
        if mode not in {"once", "repeatable"}:
            await cb.answer()
            return
        await state.update_data(repeat_mode=mode)
        if mode == "repeatable":
            await state.set_state(TaskCreate.cooldown)
            await cb.message.edit_text("Интервал между выполнениями в часах. 0 — без ограничений.")
        else:
            await state.update_data(cooldown_hours=0)
            await state.set_state(TaskCreate.preview)
            await _show_preview(cb.message, state)
        await cb.answer()

    @r.message(TaskCreate.repeat)
    async def step_repeat(message: Message, state: FSMContext) -> None:
        mode = (message.text or "").strip().lower()
        if mode not in {"once", "repeatable"}:
            await message.answer("Напишите once или repeatable, либо используйте кнопки.")
            return
        await state.update_data(repeat_mode=mode)
        if mode == "repeatable":
            await state.set_state(TaskCreate.cooldown)
            await message.answer("Интервал между выполнениями в часах. 0 — без ограничений.")
        else:
            await state.update_data(cooldown_hours=0)
            await state.set_state(TaskCreate.preview)
            await _show_preview(message, state)

    @r.message(TaskCreate.cooldown)
    async def step_cooldown(message: Message, state: FSMContext) -> None:
        try:
            hours = int(message.text or "")
            if not 0 <= hours <= 876000:
                raise ValueError
        except ValueError:
            await message.answer("Введите число часов от 0 до 876000")
            return
        await state.update_data(cooldown_hours=hours)
        await state.set_state(TaskCreate.preview)
        await _show_preview(message, state)

    async def _show_preview(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        desc = data.get("description") or "—"
        main = [
            f"Название: {html.escape(data['title'])}",
            f"Награда: {fmt(data['reward'])}",
            f"Доказательства: {_proof_types_label(data['proof_types'])}",
            f"Проверка: {'вручную' if data['approval_mode'] == 'manual' else 'автоначисление'}",
            f"Повтор: {'один раз' if data['repeat_mode'] == 'once' else 'многократно'}" + (
                f" (кулдаун {data.get('cooldown_hours', 0)} ч)" if data['repeat_mode'] == 'repeatable' else ""
            ),
        ]
        text = screen("Предпросмотр", *main, details_lines=[html.escape(desc)] if desc != "—" else None, expandable=True)
        kb = ikb(
            [btn("💾 Сохранить", "mt:save", style="success")],
            [btn("❌ Отмена", "mt:cancel", style="danger")],
        )
        await message.answer(text, reply_markup=kb)

    @r.callback_query(F.data == "mt:save", StateFilter(TaskCreate.preview))
    async def save_task(cb: CallbackQuery, state: FSMContext) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        data = await state.get_data()
        if not {"title", "reward", "proof_types", "approval_mode", "repeat_mode"} <= set(data):
            await cb.answer("Черновик устарел — начните заново.", show_alert=True)
            return
        app.db.exec(
            """INSERT INTO micro_tasks
               (title, description, reward, proof_types, approval_mode, repeat_mode, cooldown_hours, is_active, created_at)
               VALUES (?,?,?,?,?,?,?,1,?)""",
            data["title"], data.get("description") or "", data["reward"],
            json.dumps(data["proof_types"]), data["approval_mode"], data["repeat_mode"],
            data.get("cooldown_hours", 0), now()
        )
        await state.clear()
        await cb.message.answer("Задание создано.", reply_markup=tasks_kb())
        await cb.answer()

    @r.callback_query(F.data == "mt:cancel")
    async def cancel_create(cb: CallbackQuery, state: FSMContext) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        await state.clear()
        await show(cb, "Создание отменено.", tasks_kb())
        await cb.answer()

    @r.callback_query(F.data.startswith("mt:toggle:"))
    async def toggle(cb: CallbackQuery) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        tid = _callback_int(cb.data, prefix="mt:toggle:")
        if tid is None:
            await cb.answer("Задание недоступно", show_alert=True)
            return
        app.db.exec("UPDATE micro_tasks SET is_active=1-is_active WHERE id=? "
                    "AND id NOT IN (SELECT task_id FROM micro_archive)", tid)
        await view_task(cb.model_copy(update={"data": f"mt:view:{tid}"}).as_(cb.bot))

    def queue_link(sid):
        position = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE id<? AND status='pending'", sid)
        return f"mt:admin:queue:{position // 8}"

    @r.callback_query(F.data.startswith("mt:admin:queue:"))
    async def queue(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        try:
            hours = int(app.s.get("auto_reject_hours") or 48)
        except (TypeError, ValueError):
            hours = 48
        app.db.reject_stale_micro_submissions(hours)
        page = _callback_int(cb.data, prefix="mt:admin:queue:")
        if page is None:
            await cb.answer("Очередь недоступна", show_alert=True)
            return
        PAGE = 8
        total = app.db.scalar("SELECT COUNT(*) FROM micro_submissions WHERE status='pending'") or 0
        page = min(page, max(0, (total - 1) // PAGE))
        rows = app.db.all(
            "SELECT s.id, s.user_id, s.proof, t.title, u.full_name FROM micro_submissions s "
            "JOIN micro_tasks t ON t.id=s.task_id "
            "JOIN users u ON u.id=s.user_id "
            "WHERE s.status='pending' ORDER BY s.id LIMIT ? OFFSET ?",
            PAGE, page * PAGE,
        )
        if not rows:
            await show(cb, screen("Очередь заявок", "Пусто."),
                       ikb([btn("← Задания", "mt:admin:tasks"), btn("🏠 Панель", "adm:main")]))
            await cb.answer()
            return
        pages = max(1, -(-total // PAGE))
        lines = [f"На проверке: {total} · стр. {page + 1}/{pages}"]
        kb_rows = []
        for s in rows:
            name = s["full_name"] or str(s["user_id"])
            short = f"#{s['id']} {s['title'][:18]} — {name[:12]}"
            kb_rows.append([btn(short[:40], f"mt:qview:{s['id']}")])
        nav = []
        if page > 0:
            nav.append(btn("⬅️", f"mt:admin:queue:{page - 1}"))
        if (page + 1) * PAGE < total:
            nav.append(btn("➡️", f"mt:admin:queue:{page + 1}"))
        if nav:
            nav.insert(int(page > 0), btn(f"{page+1}/{pages}", f"mt:admin:queue:{page}"))
            kb_rows.append(nav)
        kb_rows.append([btn("← Задания", "mt:admin:tasks"), btn("🏠 Панель", "adm:main")])
        await show(cb, screen("Очередь заявок", *lines), ikb(*kb_rows))
        await cb.answer()

    @r.callback_query(F.data.startswith("mt:qview:"))
    async def queue_view(cb: CallbackQuery) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        sid = _callback_int(cb.data, prefix="mt:qview:")
        if sid is None:
            await cb.answer("Заявка недоступна", show_alert=True)
            return
        s = app.db.one(
            "SELECT s.*, t.title, t.reward, t.proof_types, u.full_name FROM micro_submissions s "
            "JOIN micro_tasks t ON t.id=s.task_id "
            "JOIN users u ON u.id=s.user_id WHERE s.id=?",
            sid,
        )
        if not s or s["status"] != "pending":
            await cb.answer("Уже обработано", show_alert=True)
            return
        name = html.escape(s["full_name"] or str(s["user_id"]))
        raw = str(s["proof"] or "")
        photo = "photo" in _proof_types(s) and re.fullmatch(r"(?:photo:|(?=AgAC))[A-Za-z0-9_-]{10,512}", raw)
        proof = html.escape(raw[:1500])
        if photo:
            try:
                await cb.message.answer_photo(raw.removeprefix("photo:"), caption=f"Фото · заявка №{sid}")
                proof = "📷 Фото отправлено отдельным сообщением."
            except TelegramAPIError:
                proof = "⚠️ Фото не удалось загрузить. Повторите открытие заявки."

        text = screen(
            f"Заявка #{s['id']}",
            f"Пользователь: {name} · <code>{s['user_id']}</code>",
            f"К начислению: {fmt(s['reward'])} {html.escape(str(app.currency))}",
            f"Задание: {html.escape(s['title'][:45])}",
            details_lines=[f"Доказательство:\n{proof}"] if proof else None,
            expandable=True,
        )
        kb = ikb(
            [btn("✅ Одобрить", f"mt:ok:{sid}", style="success"),
             btn("❌ Отклонить", f"mt:no:{sid}", style="danger")],
            [btn("⬅️ К очереди", queue_link(sid))],
        )
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("mt:ok:"))
    async def approve(cb: CallbackQuery) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        sid = _callback_int(cb.data, prefix="mt:ok:")
        if sid is None:
            await cb.answer("Уже обработано", show_alert=True)
            return
        try:
            reward = app.db.approve_micro_submission(sid)
            row = app.db.one("SELECT user_id,status FROM micro_submissions WHERE id=?", sid)
        except (sqlite3.Error, ValueError, OverflowError):
            return await cb.answer("Ошибка обработки. Проверьте статус в очереди перед повтором.", show_alert=True)
        if not row or row["status"] == "pending":
            return await cb.answer("Не удалось начислить награду. Проверьте заявку и сумму.", show_alert=True)
        if reward is not None:
            result = f"✅ Одобрено · +{fmt(reward)} {html.escape(str(app.currency)[:40])}"
        else:
            result = "✅ Уже одобрено" if row["status"] == "approved" else "❌ Уже отклонено"
        try:
            await cb.answer("Одобрено" if reward is not None else "Уже обработано")
        except TelegramAPIError:
            pass
        await show(cb, screen(f"Заявка №{sid}", result, f"Участник: <code>{row['user_id']}</code>"),
                   ikb([btn("← К очереди", queue_link(sid)), btn("📋 Задания", "mt:admin:tasks")]))
        if reward is not None and row["user_id"] != cb.from_user.id:
            try:
                await cb.bot.send_message(row["user_id"], f"Заявка №{sid} · {result}")
            except TelegramAPIError:
                pass

    @r.callback_query(F.data.startswith("mt:no:"))
    async def reject_start(cb: CallbackQuery, state: FSMContext) -> None:
        if not is_owner(app, cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        sid = _callback_int(cb.data, prefix="mt:no:")
        if sid is None:
            await cb.answer("Уже обработано", show_alert=True)
            return
        await state.update_data(reject_id=sid)
        await state.set_state("mt_reject_comment")
        await cb.message.answer("Напишите причину отказа или отправьте минус для отказа без комментария.",
                                reply_markup=ikb([btn("Отмена", "mt:abort_reject")]))
        await cb.answer()

    @r.callback_query(F.data == "mt:abort_reject", StateFilter("mt_reject_comment"))
    async def abort_reject(cb: CallbackQuery, state: FSMContext):
        sid = (await state.get_data()).get("reject_id", 0)
        await state.clear()
        await show(cb, "Отказ отменён.", ikb([btn("← К заявке", f"mt:qview:{sid}"), btn("Очередь", queue_link(sid))]))
        await cb.answer()

    @r.message(StateFilter("mt_reject_comment"))
    async def reject_finish(message: Message, state: FSMContext) -> None:
        if not is_owner(app, message.from_user.id):
            await state.clear()
            await message.answer("Нет доступа")
            return
        data = await state.get_data()
        sid = data.get("reject_id")
        comment = "" if message.text == "-" else (message.text or "")[:500]
        ok = bool(sid) and app.db.reject_micro_submission(int(sid), comment)
        await state.clear()
        await message.answer("Заявка отклонена." if ok else "Уже обработано.",
                             reply_markup=ikb([btn("← К очереди", queue_link(sid or 0))]))

    return r


def _mgram_owner_hint(reason: str) -> str:
    """Справка для диагностики старых подключений без включения заданий."""
    if reason == "not_configured":
        return "Проверьте раздел «Ключи интеграций» в конструкторе. Задания MGRAM отключены."
    if reason == "error":
        return "Не удалось проверить подключение MGRAM."
    return ""
