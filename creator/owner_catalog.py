"""Static destinations. Never store a user's text, a bot token or an executable callback in preferences."""

from __future__ import annotations

import re
from dataclasses import dataclass

from creator.keyboards import btn


@dataclass(frozen=True)
class Entry:
    title: str
    route: str
    synonyms: str
    templates: tuple[str, ...] = ()


INDEX = {
    "bots": Entry("🤖 Мои боты", "home:bots", "проекты список фильтр поиск экспорт закрепить"),
    "create": Entry("➕ Создать бота", "home:create", "новый шаблоны каталог демо подключить токен botfather добавить бота"),
    "money": Entry("💼 Кабинет", "home:cabinet", "профиль счет мой баланс id финансы кошелек"),
    "cash": Entry("➕ Пополнить", "cab:topup", "пополнение пополнить баланс рубли внести деньги"),
    "out": Entry("💸 Вывести", "cab:wd", "вывод средств вывести деньги заработок выплаты владельцу"),
    "requests": Entry("🧾 Мои заявки", "cab:wdl:0", "заявка вывод статус выплат"),
    "history": Entry("📜 Операции", "cab:history", "история платежи транзакции списания начисления"),
    "ref": Entry("👥 Партнёры", "home:partners", "рефералы партнерка пригласить друга ссылка"),
    "market": Entry("🛒 Готовые боты", "home:market", "купить бота продажа маркет перепродажа магазин"),
    "ads": Entry("📣 Реклама", "ad:home", "биржа заработок продвижение реклама"),
    "place": Entry("📢 Разместить", "ad:place", "рекламодатель купить рекламу создать задание"),
    "jobs": Entry("🔎 Задания", "ad:jobs:0", "найти задания заработать исполнитель"),
    "saved": Entry("⭐ Избранные задания", "ad:list:saved:new:0", "сохраненные задания"),
    "answers": Entry("Мои отклики", "ad:history:0", "выполнение сданные задания"),
    "campaign": Entry("Мои кампании", "ad:mine:0", "реклама объявления продвижение"),
    "review": Entry("Проверить отчёты", "ad:queue:0", "проверка задания отчеты рекламодатель"),
    "budget": Entry("Бюджет рекламы", "ad:ledger:0", "история расход резерв реклама"),
    "net": Entry("🌐 Рекламная сеть", "net:home", "оп платная подписка подключение сеть трафик"),
    "income": Entry("📈 Монетизация", "mon:home:30", "доход прибыль заработок статистика аналитика"),
    "help": Entry("❓ Помощь", "info:help", "справка инструкция как faq"),
    "info": Entry("📰 Информация", "home:info", "новости канал чат контакты администратор"),
    "support": Entry("💬 Поддержка", "info:report", "помощь написать проблема жалоба ошибка вопрос"),
    "ideas": Entry("💡 Идеи", "ideas", "отзывы обратная связь предложить"),
    "docs": Entry("📄 Документы", "info:docs", "оферта политика соглашение условия"),
    "contest": Entry("🏆 Конкурс", "contest:view", "призы розыгрыш"),
    "settings": Entry("⚙️ Настроить", "b:{id}:set", "настройки параметры шаблон награды вывод правила валюта приветствие"),
    "stats": Entry("📊 Статистика", "bst:{id}", "пользователи аудитория статистика бота"),
    "host": Entry("💳 Хостинг", "b:{id}:host", "продлить оплатить дни пополнить хостинг продление оплатить"),
    "vip": Entry("👑 VIP", "b:{id}:vip", "вип премиум подписка"),
    "action": Entry(
        "▶️ Управление",
        "b:{id}:g:manage",
        "действия старт запуск запустить остановить приостановить перезапустить перезапуск выключить включить",
    ),
    "sale": Entry(
        "Права и продажа", "hub:rights:{id}", "продать бота снять с продажи удалить передать смена владельца удаление передача"
    ),
    "first": Entry("Первый запуск", "setup:{id}:{template}:ready", "запуск чек лист открыть бота"),
    "content": Entry("🎨 Оформление", "b:{id}:g:content", "дизайн контент команды события активность сценарий тексты"),
    "menu": Entry("🧩 Меню бота", "dsg:{id}:open", "конструктор меню кнопки клавиатура"),
    "sub": Entry("Обязательная подписка", "setup:{id}:{template}:channel", "оп канал подписка"),
    "earn": Entry("💰 Доход бота", "b:{id}:g:earn", "интеграции рассылки mgram tgrass piarflow boostly вебхуки"),
    "lave": Entry(
        "💳 LavePay",
        "olp:{id}",
        "платежи оплата выплаты магазин лавепей настроить подключить",
        ("refbot", "microtasks", "clicker", "digishop", "gram"),
    ),
    "auto": Entry(
        "⚡ Автовыплаты",
        "c29:{id}:home",
        "звезды stars подарки аккаунт выплаты refstars журнал настроить автоматические подключить",
        ("starbot",),
    ),
}


def words(value):
    return re.findall(r"[a-zа-я0-9]+", value.casefold().replace("ё", "е"))


def matches(query):
    if not query.strip():
        return tuple(INDEX)
    if len(query) > 72 or not words(query):
        return ()
    terms = [
        t for t in words(query) if t not in {"как", "где", "мне", "хочу", "можно", "в", "у", "на", "из", "для", "с", "и", "к"}
    ]
    if not terms:
        return ()

    def score(entry):
        title = words(entry.title)
        tokens = title + words(entry.synonyms)
        if "{id}" in entry.route:
            tokens += ["бота", "боту", "боте", "ботом"]
        if all(any(t in w or (len(t) > 4 and w.startswith(t[:-2])) for w in tokens) for t in terms):
            return 1 + sum(t in title for t in terms) * 2 + sum(any(w.startswith(t) for w in title) for t in terms)
        return 0

    ranks = {k: score(e) for k, e in INDEX.items()}
    return tuple(k for k in sorted(ranks, key=ranks.get, reverse=True) if ranks[k])


def action(key):
    item = INDEX[key]
    return btn(item.title, "hub:pick:" + key + ":0" if "{id}" in item.route else item.route)


def favorites(db, uid):
    raw = db.kv_get(f"ui7b:fav:{uid}") or ""
    return list(dict.fromkeys(k for k in raw.split(",") if k in INDEX))[:4]


def pins(db, uid):
    raw = db.kv_get(f"ui7b:pin:{uid}") or ""
    ids = list(dict.fromkeys(int(k) for k in raw.split(",") if re.fullmatch("[1-9][0-9]{0,18}", k) and int(k) < 2**63))[:10]
    if not ids:
        return []
    active = {
        row["id"]
        for row in db.all(
            "SELECT id FROM bots WHERE deleted=0 AND owner_id=? AND id IN (" + ",".join("?" for _ in ids) + ")", uid, *ids
        )
    }
    return [bid for bid in ids if bid in active]


def change(db, uid, kind, value, add):
    with db.tx() as c:
        values = favorites(db, uid) if kind == "fav" else pins(db, uid)
        if kind == "fav":
            if value not in INDEX:
                return False
        else:
            row = db.bot(value)
            if not row or row["owner_id"] != uid:
                return False
        if add and value not in values:
            if len(values) >= (4 if kind == "fav" else 10):
                return False
            values.append(value)
        elif not add and value in values:
            values.remove(value)
        c.execute(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"ui7b:{kind}:{uid}", ",".join(map(str, values))),
        )
    return True


GITHUB_MENU_KEY = "menu:github"


def github_visible(db):
    return db.kv_get(GITHUB_MENU_KEY) != "0"


def home(ctx, uid, summary):
    from creator.keyboards import workspace_kb

    return workspace_kb(
        bool(summary and summary.total), admin=ctx.has_admin_panel(uid), quick=[action(k) for k in favorites(ctx.db, uid)],
        show_github=github_visible(ctx.db),
    )
