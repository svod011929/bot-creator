"""Bounded owner-only list query, ephemeral view and safe presentation. No live checks."""
from __future__ import annotations

import html
import re
import secrets
import time
from dataclasses import dataclass, replace

from child import templates
from creator.bot_setup import bot_url
from creator.keyboards import STATUS_ICON, btn, ikb
from creator.owner_catalog import pins
from creator.tgrass import child_users_for_card

STATUSES = {"all": "Все", "running": "Запущен", "stopped": "Остановлен",
            "restarting": "Перезапускается", "error": "Ошибка"}
TEMPLATES = {"all": "Все шаблоны", "clicker": "Кликер", "refbot": "Реферальный",
             "starbot": "RefStars", "microtasks": "Микрозадачи", "digishop": "Магазин", "gram": "GRAM"}
SIZE, TTL, CACHE_LIMIT = 10, 900, 128
NONCE = re.compile(r"[0-9a-f]{8}")
QUERY = re.compile(r"[A-Za-z0-9_А-Яа-яЁё\- ]{1,32}")


@dataclass(frozen=True)
class View:
    nonce: str
    query: str = ""
    status: str = "all"
    template: str = "all"
    page: int = 0
    expires: float = 0


def fresh() -> View:
    return View(secrets.token_hex(4), expires=time.monotonic() + TTL)


def normalize_query(raw: str) -> str:
    if not isinstance(raw, str) or len(raw) > 33:
        raise ValueError("Invalid search")
    query = " ".join(raw.strip().removeprefix("@").split())
    if not QUERY.fullmatch(query):
        raise ValueError("Invalid search")
    if query.isascii() and query.isdigit():
        if len(query) > 19 or not 0 < int(query) <= 2 ** 63 - 1:
            raise ValueError("Invalid ID")
        return str(int(query))
    return query.casefold()


def valid(view) -> bool:
    if (not isinstance(view, View) or not isinstance(view.nonce, str) or not NONCE.fullmatch(view.nonce)
            or not isinstance(view.query, str) or not isinstance(view.status, str) or view.status not in STATUSES
            or not isinstance(view.template, str) or view.template not in TEMPLATES
            or type(view.page) is not int or view.page < 0 or type(view.expires) not in (float, int)
            or not time.monotonic() < view.expires <= time.monotonic() + TTL):
        return False
    try:
        return not view.query or normalize_query(view.query) == view.query
    except ValueError:
        return False


def cached(ctx, uid: int) -> View | None:
    view = ctx.bot_lists.get(uid)
    if valid(view):
        return view
    ctx.bot_lists.pop(uid, None)
    return None


def remember(ctx, uid: int, view: View) -> None:
    ctx.bot_lists.pop(uid, None)
    ctx.bot_lists[uid] = replace(view, expires=time.monotonic() + TTL)
    while len(ctx.bot_lists) > CACHE_LIMIT:
        ctx.bot_lists.pop(next(iter(ctx.bot_lists)))


def page(db, uid: int, view: View):
    if view.status not in STATUSES or view.template not in TEMPLATES or type(view.page) is not int:
        raise ValueError("Invalid list")
    where, args = "owner_id=? AND deleted=0", [uid]
    if view.status != "all":
        where += " AND status=?"
        args.append(view.status)
    if view.template != "all":
        where += " AND template=?"
        args.append(view.template)
    text_query = ""
    if view.query:
        query = normalize_query(view.query)
        if query.isdigit():
            where += " AND id=?"
            args.append(int(query))
        else:
            text_query = query
    pinned = pins(db, uid)
    order = " ORDER BY id"
    if pinned:
        order = " ORDER BY (id IN (" + ",".join("?" for _ in pinned) + ")) DESC, id"
    if text_query:
        # SQLite LOWER/LIKE не понимают кириллицу, поэтому текст сверяем в Python (только боты владельца).
        found = [row for row in db.all("SELECT id,template,username,status,title FROM bots WHERE " + where
                                        + order, *args, *pinned)
                 if text_query in str(row["username"] or "").casefold()
                 or text_query in str(row["title"] or "").casefold()]
        total = len(found)
        view = replace(view, page=min(max(0, view.page), max(0, (total - 1) // SIZE)))
        rows = found[view.page * SIZE:(view.page + 1) * SIZE]
        return rows, total, view
    total = db.one("SELECT COUNT(*) AS n FROM bots WHERE " + where, *args)["n"]
    view = replace(view, page=min(max(0, view.page), max(0, (total - 1) // SIZE)))
    rows = db.all("SELECT id,template,username,status FROM bots WHERE " + where
                  + order + " LIMIT ? OFFSET ?", *args, *pinned, SIZE, view.page * SIZE)
    return rows, total, view


def template_label(view: View) -> str:
    current = "Все" if view.template == "all" else TEMPLATES[view.template]
    return ("✅ " if view.template != "all" else "") + f"🧩 Шаблон: {current}"


def picker(view: View):
    """Компактное подменю выбора шаблона (статус, поиск и страница не меняются до выбора)."""
    buttons = [btn(("✅ " if key == view.template else "") + label, data(view, "t:" + key))
               for key, label in TEMPLATES.items()]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([btn("Назад к списку", data(view, "back"))])
    return "🧩 <b>Выберите шаблон</b>\nФильтр применится к списку, поиску и экспорту.", ikb(*rows)


def data(view: View, action: str) -> str:
    return f"bl:{view.nonce}:{action}"


def render(ctx, uid: int, view: View):
    rows, total, view = page(ctx.db, uid, view)
    lines = [
        f"🤖 <b>Ваши боты</b> ({total})",
        f"Страница {view.page + 1} из {max(1, (total + SIZE - 1) // SIZE)}",
        f"Статус: {STATUSES[view.status]} · Шаблон: {TEMPLATES[view.template]} · Поиск: {'вкл' if view.query else 'выкл'}",
    ]
    # Компактный список; детали в expandable blockquote
    details = []
    buttons = []
    pinned = pins(ctx.db, uid)
    for row in rows:
        try:
            title = templates.info(row["template"]).title
        except KeyError:
            title = "Неизвестный шаблон"
        name = "@" + row["username"] if bot_url(row) else "—"
        n = child_users_for_card(ctx.cfg.bots_dir / str(row["id"]), timeout=0.1)
        users_s = "н/д" if n is None else str(n)
        status_icon = STATUS_ICON.get(row["status"], "⚪")
        # Короткая метка на кнопке для компактности
        short_title = title[:10] + "…" if len(title) > 12 else title
        short_name = name if len(name) <= 23 else name[:22] + "…"
        identity = f"ID {row['id']}" if name == "—" else short_name
        label = f"{status_icon} {identity} · {users_s} 👤 · {short_title}"
        if row["id"] in pinned:
            label = "📌 " + label
        buttons.append([btn(label, f"b:{row['id']}:open")])
        details.append(f"ID {row['id']} · {html.escape(name)} · {users_s} 👤 · {html.escape(title)}")
    if not rows:
        if not view.query and view.status == "all" and view.template == "all":
            lines.append("У вас пока нет ботов.")
            lines.append("Нажмите кнопку ниже или «🔨 Создать бота» в меню.")
            buttons.append([btn("🔨 Создать первого бота", "create")])
        else:
            lines.append("Боты по этому фильтру или поиску не найдены.")
            lines.append("Попробуйте сбросить фильтр или изменить поиск.")
    if details:
        from creator.ui import details as ui_details
        lines.append("Выберите бота по имени. ID и шаблоны — в списке ниже.")
        lines.append(ui_details(*details, expandable=True))
    nav = []
    if view.page:
        nav.append(btn("⬅️ Предыдущая", data(view, f"p:{view.page - 1}")))
    if (view.page + 1) * SIZE < total:
        nav.append(btn("Следующая ➡️", data(view, f"p:{view.page + 1}")))
    if nav:
        buttons.append(nav)
    if total or view.query or view.status != "all" or view.template != "all":
        buttons.append([btn("🔎 Поиск", data(view, "search")), btn("Фильтры", data(view, "filter"))])
        controls = [btn("📤 Экспорт", data(view, "export"))]
        if view.query or view.status != "all" or view.template != "all":
            controls.append(btn("Сбросить", data(view, "reset")))
        buttons.append(controls)
    buttons.append([btn("🏠 Главная", "home:main")])
    return "\n".join(lines), ikb(*buttons), view
