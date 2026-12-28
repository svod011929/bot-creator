"""Presentation of existing, permission-filtered child actions. No persisted navigation state."""

from child.inline_nav import menu_callback
from child.ui import btn, grid, ikb
from child.workspace import BTN_HOME

HOME = menu_callback(BTN_HOME)
MORE = "sections:"
LABELS = {
    "clicker": "🎮 Кликер",
    "refbot": "🚀 Клуб",
    "starbot": "🌟 RefStars",
    "microtasks": "📋 Задания",
    "digishop": "🛍 Магазин",
    "gram": "🎮 Арена",
}
PRIMARY = {
    "clicker": (2, 3, 0),
    "refbot": (2, 0, 1),
    "starbot": (0, 1, 2),
    "gram": (0, 1, 2),
    "digishop": (0, 1),
    "microtasks": (0, 1),
}


def split(key, base, buttons, admin, profile, withdraw, tasks):
    """Reuse the actual buttons, including URLs and future optional actions."""
    actions = {b.callback_data: b for row in buttons for b in row}
    labels = [text for row in base for text in row]
    first = [menu_callback(labels[i]) if labels[i] != "📋 Задания" else tasks for i in PRIMARY[key]]
    if key == "microtasks":
        first.extend(["ad:home", "gc:home"])
    elif key == "starbot":
        first.extend(["r9:menu", "rs:gifts"])
    first.append(tasks)
    main = []
    for route in dict.fromkeys(first):
        if route in actions and len(main) < 4:
            main.append(actions.pop(route))
    rows = grid(main, 2)
    rows.append([actions.pop(k) for k in (profile, withdraw) if k in actions])
    owner = actions.pop(admin, None)
    home = actions.pop(HOME)
    last = [btn("☰ Ещё", MORE + "0")] if actions else [home]
    if owner:
        last.append(owner)
    rows.append(last)
    return ikb(*rows), list(actions.values())


def page(actions, number, *, prefix=MORE, back=HOME):
    size = 6
    pages = max(1, (len(actions) + size - 1) // size)
    number = min(number, pages - 1)
    rows = grid(actions[number * size : (number + 1) * size], 2)
    nav = []
    if number:
        nav.append(btn("← Ранее", prefix + str(number - 1)))
    if number + 1 < pages:
        nav.append(btn("Далее →", prefix + str(number + 1)))
    if nav:
        rows.append(nav)
    rows.append([btn("🏠 Главная", back)])
    heading = "Все разделы" + (f" · {number + 1}/{pages}" if pages > 1 else "")
    return f"☰ <b>{heading}</b>\n" + ("Выберите действие." if actions else "Меню изменилось. Вернитесь на главную."), ikb(*rows)


SETTING_GROUPS = {
    "text": (
        "📝 Тексты",
        {"welcome", "about", "adventure_intro", "adventure_title", "arena_intro", "arena_title", "club_intro", "club_title"},
    ),
    "money": ("💳 Выплаты", {"currency", "min_withdraw", "withdraw_details_prompt"}),
    "bonus": ("🎁 Награды", {"ref_reward", "friend_bonus", "daily_bonus", "click_reward", "star_click_reward"}),
    "tasks": ("📋 Задания", {"tgrass_task_budget", "tgrass_task_reward", "max_pending", "auto_reject_hours"}),
    "game": (
        "🎮 Игра",
        {"min_bet", "max_bet", "max_level", "upgrade_base_cost", "duel_limit", "star_click_delay", "boost_price"},
    ),
    "other": ("⚙️ Прочее", set()),
}


def category(key):
    return next((name for name, (_, keys) in SETTING_GROUPS.items() if key in keys), "other")


def destination(items, key):
    group = category(key)
    keys = [st.key for st in items if category(st.key) == group]
    return f"adm:cfg:{group}:{keys.index(key) // 6}" if key in keys else "adm:set"


def settings_menu(items, link):
    buttons = []
    for name, (label, _) in SETTING_GROUPS.items():
        count = sum(category(st.key) == name for st in items)
        if count:
            buttons.append(btn(f"{label} · {count}", f"adm:cfg:{name}:0"))
    rows = grid(buttons, 2)
    if link:
        rows.extend(link.inline_keyboard)
    rows.append([btn("← В панель", "adm:main"), btn("🏠 Главная", HOME)])
    text = "⚙️ <b>Настройки</b>\nВыберите раздел. Цифра рядом с названием показывает количество параметров."
    if not link:
        text += "\nОбязательная подписка настраивается в конструкторе."
    return text, ikb(*rows)


STAR_GROUPS = {
    "rewards": ("🎁 Награды и игры", {"r7:settings", "rs:codes:0", "rp:manage", "rp:admin"}),
    "service": ("💬 Заявки и помощь", {"r8:queue:manual:0", "r8:fin:7:0", "r7:box:open:0", "r9:admin"}),
}


def template_buttons(app, key):
    actions = app.template.ADMIN_BUTTONS
    if key in STAR_GROUPS:
        return [btn(t, d) for t, d in actions if d in STAR_GROUPS[key][1]]
    if app.info.key != "starbot":
        return [btn(t, d) for t, d in actions]
    nested = set().union(*(routes for _, routes in STAR_GROUPS.values()))
    return [btn(t, d) for t, d in actions if d not in nested] + [
        btn(title, "adm:g:" + group) for group, (title, _) in STAR_GROUPS.items()
    ]
