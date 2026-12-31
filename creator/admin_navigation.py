"""Compact, independently testable navigation map for the full-admin workspace.

This map only chooses links. The destination handlers still authorize every
request and own all financial, operational and destructive actions.
"""

from __future__ import annotations

from dataclasses import dataclass

NAV_VERSION = "7Б.2"


@dataclass(frozen=True)
class Link:
    text: str
    data: str
    primary: bool = False


Rows = tuple[tuple[Link, ...], ...]


@dataclass(frozen=True)
class Section:
    title: str
    description: str
    rows: Rows


HOME = Link("🏠 Панель", "a:main")
ROOT: Rows = (
    (Link("📥 Требует внимания", "a:desk:queue", True), Link("🔎 Поиск", "a:desk:find")),
    (Link("👥 Клиенты", "a:g:clients"), Link("🤖 Боты", "a:g:bots")),
    (Link("💰 Финансы", "a:g:fin"), Link("📣 Реклама", "a:g:integ")),
    (Link("📝 Контент", "a:g:bc"), Link("Ещё ⋯", "a:g:more")),
    (Link("🔄 Обновить", "a:main"), Link("🏠 В Креатор", "home:main")),
)


def sections(
    *, approver: bool = False, tgrass: bool = False, piarflow: bool = False, webhooks: bool = False, mgram: bool = False
) -> dict[str, Section]:
    """All links are existing callbacks except a:g:* section destinations.

    Disabled provider handlers are not offered. Old group callbacks are kept
    for messages sent before the navigation upgrade, not linked from ROOT.
    """
    provider_rows: Rows = ()
    enabled_links = tuple(
        link
        for enabled, link in (
            (tgrass, Link("💸 TGrass", "a:tg")),
            (piarflow, Link("🚀 PiarFlow", "a:pf")),
        )
        if enabled
    )
    if enabled_links:
        provider_rows += (enabled_links,)
    if webhooks:
        provider_rows += ((Link("🔗 Вебхуки трансляции", "a:whhub"),),)
    if mgram:
        provider_rows += ((Link("📢 MGRAM · регистрация ботов", "a:mg"),),)
    provider_rows += ((Link("⚙️ Порог MGRAM", "a:mg:min"), Link("🩺 Статус сетей", "a:diag:providers")),)
    provider_rows += ((Link("🎛 Приём заявок", "cf:scope:all"), Link("🏭 Фабрики и ОП", "src:home")),)
    withdrawal_rows: Rows = ((Link("💸 Заявки на вывод", "a:wd:0"),),) if approver else ()
    links: dict[str, Section] = {
        "more": Section(
            "Ещё",
            "Настройки платформы, состояние сервисов и доступ сотрудников.",
            (
                (Link("⚙️ Настройки", "a:g:settings"), Link("🔐 Команда", "a:staff:0")),
                (Link("🩺 Система", "a:g:system"), Link("📜 Журнал", "a:alog:0")),
                (Link("⭐ Избранное", "a:desk:favs"), Link("📂 Все функции", "a:sections")),
            ),
        ),
        "clients": Section(
            "👥 Клиенты",
            "Ищите по Telegram ID, имени или @username.",
            (
                (Link("🔎 Найти клиента", "a:usearch", True),),
                (Link("👤 Все клиенты", "a:users"), Link("🗂 Фильтры CRM", "crm:open:clients")),
                (Link("📜 Журнал CRM", "a:alog:0:crm"),),
            ),
        ),
        "bots": Section(
            "🤖 Боты",
            "Откройте карточку бота или проверьте его состояние.",
            (
                (Link("🔎 Найти бота", "a:botfind", True),),
                (Link("🤖 Все боты", "a:bots"), Link("🗂 Фильтры CRM", "crm:open:bots")),
                (Link("⚠️ Проблемные", "a:problems"), Link("🎯 Состояние", "a:attention")),
                (Link("🔄 Сверка запуска", "a:diag:fleet"),),
            ),
        ),
        "fin": Section(
            "💰 Финансы",
            "Поступления, обязательства и тарифы Креатора.",
            withdrawal_rows
            + (
                (Link("📊 Сводка за неделю", "a:economy:7", True), Link("🧮 Экономика", "eco:home")),
                (Link("💵 Поступления", "a:cash"), Link("🛡 Обязательства", "a:obligations")),
                (Link("🧾 Сверка и выплаты", "a:g:reports"), Link("🏷 Тарифы", "a:prices")),
            ),
        ),
        "reports": Section(
            "🧾 Сверка и выплаты",
            "Сверьте поступления и начисления по источникам.",
            (
                (Link("🧾 Выписки", "a:evidence"), Link("💳 LavePay", "a:lave:0")),
                (Link("📊 Начисления сетей", "a:netfin"), Link("📜 Архив", "a:blreview:0")),
            ),
        ),
        "bc": Section(
            "📝 Контент",
            "Новости, рассылки и оформление интерфейса.",
            (
                (Link("📰 Опубликовать новость", "a:news", True),),
                (Link("📢 По клиентам", "a:bc"), Link("🤖 По ботам", "a:bcb")),
                (Link("🎨 Эмодзи кнопок", "ux:b"), Link("📝 Тексты", "ux:t")),
                (Link("🏆 Конкурсы", "contest:view"), Link("💡 Идеи", "a:ideas")),
            ),
        ),
        "system": Section(
            "🩺 Система",
            "Проверьте сервисы и очереди или откройте журнал.",
            (
                (Link("🩺 Диагностика", "a:diag", True), Link("📊 Статистика", "a:stats")),
                (Link("📋 Очередь запуска", "a:diag:queue:0"), Link("📜 Журнал", "a:alog:0")),
                (Link("🔔 Оповещения", "a:diag:alerts"), Link("🛠 Обслуживание", "a:g:maintenance")),
            ),
        ),
        "maintenance": Section(
            "🛠 Обслуживание",
            "Массовые операции. Перед подтверждением проверьте список ботов.",
            (
                (Link("🔄 Перезапустить все боты", "a:restartall"),),
                (Link("🧹 Очистка ботов", "a:cleanup"), Link("⚙️ Правила очистки", "a:set:cleanup")),
            ),
        ),
        "settings": Section(
            "⚙️ Настройки",
            "Начните с проверки настроек. Подписка здесь относится к самому Креатору.",
            (
                (Link("🧭 С чего начать", "src:setup", True),),
                (Link("🧩 Шаблоны и правила", "cf:home"), Link("🏭 Фабрики и ОП", "src:home")),
                (Link("🏷 Тарифы", "a:prices"), Link("🔑 Ключи интеграций", "ik:home")),
                (Link("🔒 Подписка", "a:set:gate"), Link("📞 Контакты", "a:set:contacts")),
                (Link("💡 Награда за идеи", "a:set:reward"), Link("🔐 Права", "a:staff:0")),
            ),
        ),
        "integ": Section(
            "📣 Реклама и заработок",
            "Настройте биржу, рекламную сеть и внешние сервисы.",
            (
                (Link("📣 Биржа", "ad:settings", True), Link("🌐 Сеть и ОП", "net:admin")),
                (Link("🔎 Модерация", "ad:mod:0"), Link("⚖️ Арбитраж", "ad:cases:0")),
                (Link("📈 Доходы и заявки", "a:monetization:7"), Link("🔌 Подключения", "a:g:providers")),
                (Link("📡 Источники ОП", "src:home"), Link("🎚 Условия", "a:mon:terms")),
                (Link("🧮 Экономика", "eco:home"), Link("🧾 Начисления", "a:g:reports")),
            ),
        ),
        "providers": Section(
            "🔌 Подключения сетей",
            "Управление заявками и подключениями. MGRAM — ручная регистрация ботов и статус в диагностике.",
            provider_rows,
        ),
        # Legacy entry points for previously delivered keyboards.
        "people": Section(
            "👥 Клиенты и боты",
            "Старый вход; в новой панели эти разделы разделены.",
            (
                (Link("🗂 CRM и каталог ботов", "crm:home", True),),
                (Link("👤 Пользователи", "a:users"), Link("🤖 Боты", "a:bots")),
                (Link("🎯 Требуют внимания", "a:attention"), Link("⚠️ Проблемные", "a:problems")),
                (Link("🔎 Найти бота", "a:botfind"),),
                (Link("👥 Клиенты", "a:g:clients"), Link("🤖 Каталог", "a:g:bots")),
            ),
        ),
        "tools": Section(
            "🛠 Инструменты",
            "Старый вход; новые разделы доступны с главной панели.",
            (
                (Link("🩺 Диагностика", "a:diag", True),),
                (Link("📜 Журнал", "a:alog:0"), Link("📡 Источники ОП", "src:home")),
                (Link("💡 Идеи пользователей", "a:ideas"), Link("🏆 Конкурсы", "contest:view")),
                (Link("🔄 Перезапустить все боты", "a:restartall"),),
                (Link("🧹 Очистка ботов", "a:cleanup"),),
            ),
        ),
    }
    return links


PARENTS = {
    "reports": ("fin", "Финансы"),
    "maintenance": ("system", "Система"),
    "providers": ("integ", "Реклама"),
    "settings": ("more", "Ещё"),
    "system": ("more", "Ещё"),
}


def footer(key: str) -> tuple[Link, ...]:
    if key in PARENTS:
        dest, label = PARENTS[key]
        return Link("← " + label, "a:g:" + dest), HOME
    return (HOME,)


def dashboard_lines(fleet, queue, warning_count: int) -> tuple[str, ...]:
    return (
        f"👥 Клиентов: <b>{fleet.users}</b> · 🤖 Ботов: <b>{fleet.total}</b>",
        f"По супервизору: {fleet.live} · в БД running: {fleet.recorded_running}",
        f"Ошибки: {fleet.errors} · ждут запуска: {len(fleet.missing)}",
        f"Очередь: {queue.pending} · локальные предупреждения: {warning_count}",
    )
