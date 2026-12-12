"""Compact, independently testable navigation map for the full-admin workspace.

This map only chooses links. The destination handlers still authorize every
request and own all financial, operational and destructive actions.
"""
from __future__ import annotations

from dataclasses import dataclass

NAV_VERSION = "2.1"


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
    (Link("👥 Клиенты", "a:g:clients"), Link("🤖 Боты", "a:g:bots")),
    (Link("💰 Финансы", "a:g:fin"), Link("📈 Монетизация", "a:g:integ")),
    (Link("📣 Контент", "a:g:bc"), Link("🩺 Система", "a:g:system")),
    (Link("⚙️ Настройки", "a:g:settings"), Link("🔐 Команда", "a:staff:0")),
    (Link("🔄 Обновить обзор", "a:main"),),
)


def sections(*, approver: bool = False, tgrass: bool = False, piarflow: bool = False,
             webhooks: bool = False) -> dict[str, Section]:
    """All links are existing callbacks except a:g:* section destinations.

    Disabled provider handlers are not offered. Old group callbacks are kept
    for messages sent before the navigation upgrade, not linked from ROOT.
    """
    provider_rows: Rows = ((Link("🚀 Заявки Boostly", "a:bl:list", True),),)
    enabled_links = tuple(link for enabled, link in (
        (tgrass, Link("💸 TGrass", "a:tg")),
        (piarflow, Link("🚀 PiarFlow", "a:pf")),
    ) if enabled)
    if enabled_links:
        provider_rows += (enabled_links,)
    if webhooks:
        provider_rows += ((Link("🔗 Вебхуки трансляции", "a:whhub"),),)
    provider_rows += ((Link("🔌 Статус сетей и MGRAM", "a:diag:providers"),),)
    withdrawal_rows: Rows = ((Link("💸 Заявки на вывод", "a:wd:0"),),) if approver else ()
    links: dict[str, Section] = {
        "clients": Section("👥 Клиенты", "Поиск, статусы, обращения и история клиентов.", (
            (Link("🗂 CRM · клиенты", "crm:open:clients", True),),
            (Link("👤 Аккаунты и балансы", "a:users"),),
            (Link("🔎 Найти клиента", "a:usearch"), Link("📜 Журнал CRM", "a:alog:0:crm")),
        )),
        "bots": Section("🤖 Боты", "Каталог, фильтры, состояние и эксплуатация дочерних ботов.", (
            (Link("🗂 Каталог с фильтрами", "crm:open:bots", True),),
            (Link("🎯 Внимание", "a:attention"), Link("⚠️ Проблемные", "a:problems")),
            (Link("🔎 Найти бота", "a:botfind"), Link("📋 Все статусы", "a:bots")),
            (Link("🔄 Сверка запуска", "a:diag:fleet"),),
        )),
        "fin": Section("💰 Финансы", "Оборот, обязательства, поступления и тарифы. Не смешивайте баланс и прибыль.", (
            (Link("📊 Финансовая сводка", "a:economy:7", True), Link("🧮 Экономика", "eco:home")),
            (Link("💰 Поступления", "a:cash"), Link("🧾 Выписки", "a:evidence")),
            (Link("🛡 Обязательства", "a:obligations"), Link("📊 Начисления", "a:netfin")),
            (Link("💳 LavePay", "a:lave:0"), Link("💰 Тарифы", "a:prices")),
        ) + withdrawal_rows),
        "bc": Section("📣 Контент и коммуникации", "Публикации, рассылки, конкурсы и обратная связь.", (
            (Link("📰 Новость в бот и канал", "a:news", True),),
            (Link("📢 Рассылка", "a:bc"), Link("🤖 По ботам", "a:bcb")),
            (Link("🏆 Конкурсы", "contest:view"), Link("💡 Идеи", "a:ideas")),
        )),
        "system": Section("🩺 Система", "Локальная диагностика, очереди, журнал и обслуживание.", (
            (Link("🩺 Центр диагностики", "a:diag", True),),
            (Link("📊 Статистика", "a:stats"), Link("📋 Очередь", "a:diag:queue:0")),
            (Link("📜 Журнал действий", "a:alog:0"),),
            (Link("🛠 Обслуживание", "a:g:maintenance"),),
        )),
        "maintenance": Section("🛠 Обслуживание", "Здесь находятся массовые и потенциально разрушительные операции.", (
            (Link("🔄 Перезапустить все боты", "a:restartall"),),
            (Link("🧹 Очистка ботов", "a:cleanup"),),
            (Link("⚙️ Настройки очистки", "a:set:cleanup"),),
        )),
        "settings": Section("⚙️ Настройки", "Шаблоны, правила приёма, цены, подписка, поддержка и доступы.", (
            (Link("⚙️ Центр конфигурации", "cf:home", True),),
            (Link("💰 Цены и тарифы", "a:prices"), Link("🔑 Ключи интеграций", "ik:home")),
            (Link("🔒 Обязательная подписка", "a:set:gate"),),
            (Link("💡 Награда за идеи", "a:set:reward"), Link("📞 Контакты", "a:set:contacts")),
            (Link("🧹 Настройки очистки", "a:set:cleanup"), Link("👥 Команда и права", "a:staff:0")),
        )),
        "integ": Section("📈 Монетизация", "Заявки и доходы сетей, условия подключения, источники и состояние API.", (
            (Link("📊 Монетизация и заявки", "a:monetization:7", True), Link("🧮 Экономика", "eco:home")),
            (Link("🔎 Сверка Boostly", "a:blreview:0"), Link("📊 Начисления", "a:netfin")),
            (Link("🔌 Подключения сетей", "a:g:providers"), Link("🎚 Приём заявок", "cf:scope:all")),
            (Link("📡 Источники ОП", "src:home"), Link("🔑 Ключи", "ik:home")),
            (Link("🩺 Состояние API", "a:diag:providers"), Link("🎚 Условия сетей", "a:mon:terms")),
        )),
        "providers": Section("🔌 Подключения сетей", "Управление заявками и подключениями. MGRAM — статус в диагностике.",
                             provider_rows),
        # Legacy entry points for previously delivered keyboards.
        "people": Section("👥 Клиенты и боты", "Старый вход; в новой панели эти разделы разделены.", (
            (Link("🗂 CRM и каталог ботов", "crm:home", True),),
            (Link("👤 Пользователи", "a:users"), Link("🤖 Боты", "a:bots")),
            (Link("🎯 Требуют внимания", "a:attention"), Link("⚠️ Проблемные", "a:problems")),
            (Link("🔎 Найти бота", "a:botfind"),),
            (Link("👥 Клиенты", "a:g:clients"), Link("🤖 Каталог", "a:g:bots")),
        )),
        "tools": Section("🛠 Инструменты", "Старый вход; новые разделы доступны с главной панели.", (
            (Link("🩺 Диагностика", "a:diag", True),),
            (Link("📜 Журнал", "a:alog:0"), Link("📡 Источники ОП", "src:home")),
            (Link("💡 Идеи пользователей", "a:ideas"), Link("🏆 Конкурсы", "contest:view")),
            (Link("🚀 Заявки Boostly", "a:bl:list"),),
            (Link("🔄 Перезапустить все боты", "a:restartall"),),
            (Link("🧹 Очистка ботов", "a:cleanup"),),
        )),
    }
    return links


def footer(key: str) -> tuple[Link, ...]:
    if key == "maintenance":
        return Link("⬅️ Система", "a:g:system"), HOME
    if key == "providers":
        return Link("⬅️ Монетизация", "a:g:integ"), HOME
    return (HOME,)


def dashboard_lines(fleet, queue, warning_count: int) -> tuple[str, ...]:
    return (
        f"👥 Клиентов: <b>{fleet.users}</b> · 🤖 Ботов: <b>{fleet.total}</b>",
        f"По супервизору: {fleet.live} · в БД running: {fleet.recorded_running}",
        f"Ошибки: {fleet.errors} · ждут запуска: {len(fleet.missing)}",
        f"Очередь: {queue.pending} · локальные предупреждения: {warning_count}",
    )
