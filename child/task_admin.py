"""Owner task catalog. Archiving retains completion keys across restores."""

import html
import re

from aiogram import F

from child.money import fmt
from child.task_center_ui import unit
from child.ui import btn, ikb, show
from child.withdrawals import is_owner
from child.workspace import private_chat

SIZE = 6


def catalog(app, active=1, page=0):
    db = app.db
    total = db.scalar("SELECT COUNT(*) FROM tasks WHERE active=?", active)
    last = max(0, (total - 1) // SIZE)
    page = min(last, max(0, page))
    items = db.all(
        "SELECT id,title,reward FROM tasks WHERE active=? ORDER BY id DESC LIMIT ? OFFSET ?", active, SIZE, page * SIZE
    )
    rows = [[btn("➕ Добавить задание", "tadd", "primary")]]
    rows += [[btn(f"{t['title'][:29]} · {fmt(t['reward'])} {unit(app)}", f"own:card:{active}:{page}:{t['id']}")] for t in items]
    if last:
        nav = []
        if page:
            nav.append(btn("‹ Назад", f"own:list:{active}:{page - 1}"))
        if page < last:
            nav.append(btn("Далее ›", f"own:list:{active}:{page + 1}"))
        rows.append(nav)
    rows.append([btn("🗂 Архив" if active else "📋 Активные", f"own:list:{1 - active}:0")])
    rows.append([btn("💎 Награда TGrass", "set:tgrass_task_reward"), btn("Бюджет", "set:tgrass_task_budget")])
    rows.append([btn("‹ Панель", "adm:main"), btn("Как видит игрок" if app.info.key == "gram" else "Предпросмотр", "tc:open")])
    title = "Активные задания" if active else "Архив заданий"
    tip = "Выберите задание для просмотра и управления." if items else ("Создайте первое задание." if active else "Архив пуст.")
    return f"📋 <b>{title}</b> · {total}\nСтраница {page + 1} из {last + 1}\n\n{tip}", ikb(*rows)


def register(router, app):
    @router.callback_query((F.data == "adm:tasks") | F.data.startswith("own:") | F.data.startswith("tdel:"))
    async def manage(cb, state):
        uid = cb.from_user.id
        if not cb.message or not private_chat(cb.message.chat.type, cb.message.chat.id, uid) or not is_owner(app, uid):
            return await cb.answer("Только для владельца в личном чате.", show_alert=True)
        data = cb.data
        if data == "adm:tasks":
            data = "own:list:1:0"
        if re.fullmatch("tdel:[0-9]{1,18}", data):
            data = "own:card:1:0:" + data[5:]
        m = re.fullmatch(r"own:(list|card|ask|apply):([01]):([0-9]{1,7})(?::([0-9]{1,18}))?", data)
        if not m or (m[1] != "list" and not m[4]):
            return await cb.answer("Откройте список заново.")
        action, active, page, tid = m[1], int(m[2]), int(m[3]), int(m[4] or 0)
        previous = (await state.get_data()).get("task_confirmation")
        await state.clear()
        if action == "list":
            await cb.answer()
            return await show(cb, *catalog(app, active, page))
        t = app.db.one("SELECT * FROM tasks WHERE id=? AND active=?", tid, active)
        if not t:
            await cb.answer("Список изменился. Обновил страницу.")
            return await show(cb, *catalog(app, active, page))
        if action == "apply":
            if previous != data:
                return await cb.answer("Подтверждение устарело. Откройте карточку задания.", show_alert=True)
            if not is_owner(app, uid):
                return await cb.answer("Нет доступа")
            change = app.db.exec("UPDATE tasks SET active=? WHERE id=? AND active=?", 1 - active, tid, active)
            notice = ("Задание в архиве" if active else "Задание восстановлено") if change.rowcount else "Уже обработано"
            await cb.answer(notice)
            return await show(cb, *catalog(app, active, page))
        address = f"{active}:{page}:{tid}"
        done = app.db.scalar("SELECT COUNT(*) FROM task_done WHERE task_id=?", tid)
        check = html.escape(t["channel"] or "Без проверки подписки")
        text = (
            f"📋 <b>{html.escape(t['title'])}</b>\n\nНаграда · {fmt(t['reward'])} {html.escape(unit(app))}\n"
            f"Выполнений · {done}\n{check}\n{html.escape(t['url'])}"
        )
        label = "Убрать в архив" if active else "Восстановить"
        if action == "ask":
            await state.update_data(task_confirmation="own:apply:" + address)
            text += f"\n\n<b>{label}?</b>\nИстория сохранится. Повторных начислений не будет."
            rows = [
                [
                    btn("Подтверждаю", "own:apply:" + address, "danger" if active else "success"),
                    btn("Отмена", "own:card:" + address),
                ]
            ]
        else:
            rows = [[btn(label, "own:ask:" + address)]]
        rows.append([btn("‹ К списку", f"own:list:{active}:{page}")])
        await cb.answer()
        await show(cb, text, ikb(*rows))
