"""Private admin dashboard. Only the current set of allowed links can become shortcuts."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from creator.admin_navigation import Link
from creator.diagnostics import fleet, issues, runtime_queue, sockets
from creator.keyboards import btn, ikb
from creator.ui import screen

PAGE = 6
ALIASES = {
    "a:usearch": "человек пользователь владелец id бан блокировка пополнить изменить баланс",
    "a:botfind": "владелец id username найти проект запуск остановить удалить",
    "a:users": "пользователи забаненные баланс",
    "a:bots": "каталог фильтр по статусу шаблону",
    "a:wd:0": "выплатить деньги вывод выплаты заявки",
    "a:prices": "цены цена шаблона рефералы процент курс хостинг vip вип комиссия",
    "a:cash": "деньги доход оборот платежи",
    "a:economy:7": "финансы статистика выручка доходы",
    "a:obligations": "резервы долги",
    "a:blreview:0": "архив начислений boostly",
    "a:mg": "mgram регистрация рассылки",
    "a:monetization:7": "монетизация сеть доход от рекламы",
    "a:mon:terms": "условия сетей монетизация",
    "a:netfin": "вознаграждения сети",
    "a:diag:providers": "интеграции api сервисы",
    "a:diag:fleet": "проверка процессы недоступные боты",
    "a:diag:queue:0": "фоновые задачи",
    "a:alog:0": "история аудит действия администраторов логи",
    "a:staff:0": "сотрудники выдать доступ роли права администраторы команда",
    "a:set:gate": "обязательная подписка оп канал",
    "a:set:contacts": "ссылки чат поддержка канал администратор",
    "a:set:cleanup": "автоочистка удаление старых ботов",
    "a:g:maintenance": "массовые перезапуск перезапустить очистка удалить ботов",
    "cf:home": "конфигурация включить выключить прием заказов ограничения",
    "cf:scope:all": "глобальные настройки",
    "ik:home": "подключить интеграции api ключи токены",
    "src:home": "трафик подписка спонсоры фабрика фабрики трансляция tgrass пиарфлоу piarflow",
    "a:bc": "рассылка пользователям по клиентам",
    "a:bcb": "рассылка по ботам",
    "a:news": "пост канал новость публикация",
    "ad:settings": "кампании управление биржа рекламы комиссия",
    "ad:cases:0": "споры жалобы",
    "ad:mod:0": "проверка рекламы объявления",
    "net:admin": "рекламная сеть платная подписка",
    "ux:b": "кнопки смайлы иконки оформление эмодзи",
    "ux:t": "изменить текст интерфейса",
}
TITLES = {
    "crm:open:clients": "🗂 CRM клиентов",
    "crm:open:bots": "🗂 CRM ботов",
    "a:bc": "Рассылка клиентам",
    "a:bcb": "Рассылка по ботам",
    "a:mon:terms": "Условия сетей",
    "a:staff:0": "🔐 Команда и права",
    "a:blreview:0": "Архив начислений",
    "a:diag:providers": "Статус интеграций",
}


def catalog(groups):
    links = {"a:desk:queue": Link("📥 Требует внимания", "a:desk:queue")}
    for name, group in groups.items():
        if name in {"people", "tools", "maintenance"}:
            continue
        for row in group.rows:
            for link in row:
                if link.data.startswith("a:desk:") or link.data == "a:sections":
                    continue
                links.setdefault(link.data, Link(TITLES.get(link.data, link.text), link.data))
    for name in ("clients", "bots", "fin", "integ", "bc"):
        links["a:g:" + name] = Link(groups[name].title, "a:g:" + name)
    return links


def words(value):
    return re.findall("[a-zа-я0-9]+", value.casefold().replace("ё", "е"))


def find(items, query):
    if not query:
        return tuple(items)
    parts = [s for s in words(query) if s not in {"покажи", "где", "как", "мне", "найти", "на", "и", "в", "для", "с"}]
    if not parts or len(query) > 72:
        return ()
    result = {}
    for dest, link in items.items():
        title = words(link.text)
        tokens = title + words(ALIASES.get(dest, ""))
        if all(any(t in w or (len(t) > 4 and w.startswith(t[:-2])) for w in tokens) for t in parts):
            result[dest] = sum(2 if t in title else int(any(w.startswith(t) for w in title)) for t in parts)
    return tuple(sorted(result, key=result.get, reverse=True))


def favorites(db, uid, items):
    raw = db.kv_get(f"ui7b:admin:{uid}") or ""
    return list(dict.fromkeys(x for x in raw.split(",") if x in items))[:4]


def pin(db, uid, items, key, add):
    if key not in items:
        return False
    with db.tx():
        values = favorites(db, uid, items)
        if add and key not in values:
            if len(values) >= 4:
                return False
            values.append(key)
        elif not add and key in values:
            values.remove(key)
        db.kv_set(f"ui7b:admin:{uid}", ",".join(values))
    return True


def results(ctx, uid, items, page, query=None):
    if query is not None:
        ctx.admin_results[uid] = (time.monotonic(), find(items, query))
    stamp, keys = ctx.admin_results.get(uid, (0, tuple(items)))
    if time.monotonic() - stamp > 900:
        keys = tuple(items)
    keys = [key for key in keys if key in items]
    page = min(page, max(0, (len(keys) - 1) // PAGE))
    stars = favorites(ctx.db, uid, items)
    rows = []
    for key in keys[page * PAGE : (page + 1) * PAGE]:
        op, symbol = ("del", "★") if key in stars else ("add", "☆")
        rows.append([btn(items[key].text, key), btn(symbol, f"a:desk:{op}:{page}:{key}")])
    arrows = []
    if page:
        arrows.append(btn("← Ранее", f"a:desk:page:{page - 1}"))
    if (page + 1) * PAGE < len(keys):
        arrows.append(btn("Далее →", f"a:desk:page:{page + 1}"))
    text = (
        f"🔎 <b>Функции админки · {len(keys)}</b>\n☆ закрепляет на панели. Выбрано {len(stars)} из 4."
        if keys
        else "Ничего не найдено. Попробуйте «тарифы», «права» или «рассылка»."
    )
    return text, ikb(
        *rows,
        arrows,
        [btn("🔎 Поиск", "a:desk:find"), btn("⭐ Избранное", "a:desk:favs")],
        [btn("← Ещё", "a:g:more"), btn("🏠 Панель", "a:main")],
    )


def pinned_view(ctx, uid, items):
    keys = favorites(ctx.db, uid, items)
    rows = [[btn(items[k].text, k), btn("Убрать", "a:desk:drop:" + k)] for k in keys]
    return screen("⭐ Избранное админа", f"На панели закреплено {len(keys)} из 4. Выберите ☆ рядом с функцией."), ikb(
        *rows,
        [btn("Выбрать функции", "a:sections"), btn("🔎 Поиск", "a:desk:find")],
        [btn("← Ещё", "a:g:more"), btn("🏠 Панель", "a:main")],
    )


@dataclass(frozen=True)
class Task:
    label: str
    dest: str
    count: int


def tasks(ctx, uid, snapshot=None):
    db = ctx.db

    def number(sql):
        return db.scalar(sql) or 0

    if snapshot is None:
        data = fleet(db, ctx.sup)
        queue = runtime_queue(db)
        alerts = issues(ctx.ops.snapshot(), sockets(ctx.cfg, ctx.ops), queue)
    else:
        data,queue,alerts=snapshot
    rows = []
    if uid == ctx.cfg.approver:
        rows.append(Task("💸 Вывод средств", "a:wd:0", number("SELECT count(*) FROM withdrawal_requests WHERE status='pending'")))
    rows.extend(
        [
            Task("📣 Реклама на проверке", "ad:mod:0", number("SELECT count(*) FROM ad_campaigns WHERE status='review'")),
            Task(
                "⚖️ Споры",
                "ad:cases:0",
                number("SELECT count(*) FROM exchange_cases e JOIN ad_reports r ON e.report=r.id WHERE r.status='pending'"),
            ),
            Task("⚠️ Ошибки ботов", "a:attention:0:error", data.errors),
            Task("🤖 Ждут запуска", "a:diag:fleet:missing:0", len(data.missing)),
            Task("📋 Очередь команд", "a:diag:queue:0", queue.pending),
            Task("🩺 Предупреждения", "a:diag", len(alerts)),
        ]
    )
    for service, table, title, path in (
        (ctx.tgrass, "tgrass_bots", "TGrass", "a:tgl:pending"),
        (ctx.piarflow, "pf_bots", "PiarFlow", "a:pfl:pending"),
    ):
        if service is not None:
            rows.append(
                Task(
                    title,
                    path,
                    number(
                        f"SELECT count(*) FROM {table} p JOIN bots b ON b.id=p.bot_id WHERE b.deleted=0 AND p.status='pending'"
                    ),
                )
            )
    return [t for t in rows if t.count]


def inbox(ctx, uid):
    pending = tasks(ctx, uid)
    info = (
        "Показаны только непустые очереди. Один бот может входить в несколько списков."
        if pending
        else "Нет ожидающих проверок, ошибок или предупреждений."
    )
    rows = [[btn(f"{t.label} · {t.count}", t.dest)] for t in pending]
    return screen("📥 Требует внимания", info), ikb(*rows, [btn("🔄 Обновить", "a:desk:queue"), btn("🏠 Панель", "a:main")])
