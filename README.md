<!-- kododrive-readme-style -->

<div align="center">
  <img src="./assets/readme-header.svg" width="100%" alt="Bot Creator" />
</div>

<br/>

<div align="center">
  <img src="./assets/readme-meta.svg" width="100%" alt="meta" />
</div>

<br/>

<p align="center">
  <a href="https://github.com/svod011929/bot-creator"><img src="https://img.shields.io/badge/GitHub-bot--creator-0D1117?style=for-the-badge&logo=github&logoColor=26A5E4" alt="repo" /></a>
  <a href="https://t.me/DDDDEVELOPER"><img src="https://img.shields.io/badge/Telegram-@DDDDEVELOPER-26A5E4?style=for-the-badge&logo=telegram&logoColor=white" alt="tg" /></a>
  <a href="https://github.com/svod011929"><img src="https://img.shields.io/badge/Author-svod011929-7C3AED?style=for-the-badge&logo=github&logoColor=white" alt="author" /></a>
  <img src="https://img.shields.io/badge/version-7B.3-26A5E4?style=for-the-badge" alt="version" />
</p>

<!-- /kododrive-readme-style -->

# Bot Creator · 7Б.3

Конструктор Telegram-ботов на **Python 3.10+ / aiogram 3** и **SQLite**. Пользователь выбирает шаблон, подключает токен своего бота и запускает его с хостингом, оплатой, обязательной подпиской и заработком на показах — не оставляя Telegram.

Живой конструктор: [@DDDCReatorBot](https://t.me/DDDCReatorBot). Автор: [KodoDrive](https://github.com/svod011929) · [Telegram](https://t.me/DDDDEVELOPER)

## Установка на чистый сервер Ubuntu

Подключитесь к серверу по SSH под пользователем с правами `sudo`. Подготовьте токен от [@BotFather](https://t.me/BotFather) и свой числовой Telegram ID. Для запуска бота в Telegram домен не нужен.

Скопируйте **всю строку** в терминал сервера. Команда скачает [установщик 7Б.3](https://github.com/svod011929/bot-creator/releases/tag/v7B.3), сверит SHA-256 и запустит мастер.

```bash
f=$(mktemp) && wget -q --show-progress -O "$f" https://github.com/svod011929/bot-creator/releases/download/v7B.3/install_creator_7b3.sh && echo "be78ac63fc9fcfcf55786329674f5e55f3985686a1d88ca3449a943a663b0ce0  $f" | sha256sum -c - && sudo bash "$f" && rm -f "$f"
```

[Пошаговая инструкция](#первый-запуск-по-шагам) · [Решение проблем](#если-что-то-пошло-не-так) · [Установка в Pterodactyl без SSH](https://github.com/svod011929/bot-creator/tree/pterodactyl#readme)

> Для первой установки используйте `install_creator_7b3.sh`. Файл `update_7b3_interfaces.sh` рассчитан на существующую установку проекта с доменом `bnbb.tech`. На пустом сервере он выдаст `Unsupported installation path`.

> **Для ИИ / For AI:** сначала прочитайте [`AI_RULES.md`](./AI_RULES.md). Если проверяете проект на ошибки и оптимизируете его, затем откройте [`AI_AUDIT_TASK.md`](./AI_AUDIT_TASK.md). Работайте только с этим снимком, не со старыми архивами. Возвращайте diff или только изменённые файлы и не удаляйте тесты.


<div align="center">

![Python](https://img.shields.io/badge/Python-3.10%2B-blue?style=for-the-badge&logo=python)
![aiogram](https://img.shields.io/badge/aiogram-3.x-009688?style=for-the-badge)
![SQLite](https://img.shields.io/badge/SQLite-aiosqlite-003B57?style=for-the-badge&logo=sqlite)

</div>

<div align="center">
  <img src="./assets/readme-features.svg" width="100%" alt="features" />
</div>

---

## 📋 Содержание

- [Возможности](#-возможности)
- [Стек и архитектура](#-стек-и-архитектура)
- [Структура проекта](#-структура-проекта)
- [Первый запуск по шагам](#первый-запуск-по-шагам)
- [Ручная установка из исходников](#ручная-установка-из-исходников)
- [Переменные окружения](#-переменные-окружения)
- [Тесты](#-тесты)
- [Деплой](#-деплой)
- [Автор](#-автор)
- [Правила для ИИ](./AI_RULES.md)
- [Задание на проверку](./AI_AUDIT_TASK.md)
- [Проекты KodoDrive](#проекты-kododrive)

## ✨ Возможности

### 🧩 Шаблоны дочерних ботов

| Шаблон | Возможности |
| --- | --- |
| [Кликер](https://t.me/DDDClickerBot) | Нажатия, улучшения, миссии, экспедиции и события |
| Реферальный клуб | Приглашения, кампании, викторины и команды |
| [RefStars](https://t.me/DDDFreeStarsBot) | Награды за друзей, подарки, промокоды, заявки на вывод и поддержка |
| [Microtasks](https://t.me/DDDMicroTasksBot) | Задания, проверка отчётов и кабинет рекламодателя |
| [Цифровой магазин](https://t.me/DDDShopBot) | Каталог, заказы и выдача цифровых товаров |
| GRAM Арена | Игры, дуэли и кланы с отдельным учётом тренировочных очков |

### Навигация и веб-кабинет

- В Telegram откройте `/menu`. Дополнительные действия собраны в разделе «Ещё». Опубликованные владельцами раскладки сохраняются.
- В дочернем боте команда `/admin` открывает панель владельца. В ней есть отдельные разделы для заявок, настроек и функций выбранного шаблона.
- В Mini App владелец может открыть карточку бота, посмотреть аналитику и настроить оформление. В веб-админке поиск доступен на вкладке «Ещё».
- Биржа и рекламная сеть связывают кампании с площадками дочерних ботов. Доступность чеков, рекламы и автоматических выплат зависит от шаблона и настроек.

[История обновлений](CHANGES.md) · [Инструкции по запуску](#первый-запуск-по-шагам)

### 🏠 Хостинг и VIP

Создание бота оплачивается по тарифу шаблона. Дальше списываются дни хостинга, есть стартовый пакет дней и отдельный VIP-тариф. Цены задаются в окружении и правятся в админке, без правок кода.

### 💳 Платежи

Пополнение баланса конструктора и оплаты идут через [LavePay](https://t.me/laveshka?startapp=ref_p8lzxfvu). Владелец дочернего бота может подключить свой магазин для выводов USDT TRC-20. Вывод заработанного в конструкторе — заявками, с подтверждением назначенного сотрудника. Для RefStars предусмотрены отдельные настройки автовыплат с аккаунта владельца, журнал операций и отчёты.

### 📣 Обязательная подписка и источники трафика

В дочерних ботах подключаются **TGrass** и **PiarFlow**: задания на подписку, награды, вебхуки отписок и штрафы. Ключи и токены источников живут только у конструктора, в процесс дочернего бота они не передаются.

### 📡 Заработок на показах (MGRAM)

Владелец может подключить заработок на показах рекламы в своём боте. Партнёрский ключ хранится только в окружении конструктора и не попадает в дочерний процесс.

### 💡 Идеи и обратная связь

Пользователи предлагают идеи и голосуют за них в разделе «Информация». Если администратор принимает идею, автор один раз получает награду на баланс. Размер награды настраивается в админке (по умолчанию 50 ₽).

### 📰 Новости

Из админки можно опубликовать новость: сообщение уходит пользователям конструктора и, если бот — администратор канала, дублируется в канал.

### 🔒 Подписка на канал и чат конструктора

Опциональный входной фильтр: пользователь подписывается на канал и чат конструктора, чтобы пользоваться меню. Админы, команда `/start` и юридические документы проверку не проходят. Работают публичные `@username` и закрытые пригласительные ссылки (для закрытых конструктор должен быть администратором, нужен числовой ID чата). По умолчанию фильтр выключен и включается в настройках.

### 📄 Документы

В «Информации» — пользовательское соглашение, политика конфиденциальности и оферта: короткий текст в чате и полная версия в PDF.

### 🛠 Админ-панель

Панель доступна только администраторам, внутри Telegram:

- пользователи, поиск, журнал операций;
- рассылки и новости;
- финансы, заявки на вывод, экран «Цены и тарифы»;
- источники TGrass / PiarFlow;
- идеи пользователей;
- настройки: обязательная подписка, контакты поддержки, награда за идеи.

## 🏗 Стек и архитектура

- **Язык и фреймворк:** Python 3.10+, aiogram 3
- **База:** SQLite (учёт конструктора отдельно от баз дочерних ботов)
- **Процессы:** конструктор запускает дочерние боты через супервизор
- **Режимы дочерних ботов** (`CHILD_RUNTIME`):
  - `process` — отдельный процесс на каждый бот (по умолчанию);
  - `shared` — один worker-процесс и Unix-сокет, удобнее при большом числе ботов

Секреты конструктора (токен, платёжные ключи, ключи источников, партнёрский ключ, ключ шифрования выводов) в окружение дочернего процесса не передаются: туда попадает только явный белый список переменных.

## 📁 Структура проекта

```
bot-creator/
├── creator/          # конструктор: хендлеры, биллинг, супервизор, интеграции
├── child/            # шаблоны и рантайм дочерних ботов
├── tests/            # pytest
├── docs/             # описания шаблонов и студий
├── scripts/          # вспомогательные проверки
├── .env.example      # имена переменных, без значений
├── requirements.txt
└── pyproject.toml
```

Запуск конструктора: `python -m creator`. Проверка без Telegram: `python -m creator --dry-run`.

## Первый запуск по шагам

### Подготовьте сервер и Telegram

1. Откройте [@BotFather](https://t.me/BotFather) в Telegram. Отправьте `/newbot`, задайте имя и уникальный username с окончанием `bot`. Сохраните полученный токен. Для уже созданного бота токен можно получить через `/mybots`.
2. Узнайте числовой ID **своего личного аккаунта** Telegram, например через [@userinfobot](https://t.me/userinfobot). Этот аккаунт получит доступ к админке. Токен бота никому не отправляйте.
3. Если нужен веб-кабинет, направьте отдельный домен, например `app.example.org`, на сервер через DNS-запись `A` с его IPv4. Для автоматического HTTPS разрешите входящие подключения TCP на порты 80 и 443 в панели хостинга и на сервере. Без веб-кабинета этот шаг можно пропустить.
4. Откройте SSH-клиент, укажите IP сервера и войдите под пользователем с правами `sudo`. Нужен чистый сервер Ubuntu с systemd. Выполните [команду установки](#установка-на-чистый-сервер-ubuntu) один раз. Дождитесь подготовки Python и появления первого вопроса.

### Пройдите пять шагов мастера

| Шаг | Что ввести |
| --- | --- |
| **1. Бот** | Вставьте токен целиком и нажмите Enter. Ввод скрыт. Проверьте, что Telegram подтвердил username нужного бота. |
| **2. Домен** | Для работы только в Telegram нажмите Enter. Для Mini App введите свой домен. Если мастер предложит Caddy, введите `да` для настройки HTTPS. Оставьте локальный порт `8098`, если он свободен. |
| **3. Администратор** | Введите свой числовой ID. Если бота создавали с этого же аккаунта, подтвердите это нажатием Enter. |
| **4. Контакты и боты** | Укажите поддержку, канал и чат в формате `@username` или `https://t.me/…`. Ненужные поля пропустите клавишей Enter. Режим `1` экономит память, режим `2` запускает отдельный процесс для каждого дочернего бота. |
| **5. Подтверждение** | Сверьте имя бота, ID, домен и контакты. Введите `ДА` и нажмите Enter. Оставьте SSH-сеанс открытым до сообщения «Креатор запущен». |

Если Caddy уже установлен или порты 80 и 443 заняты, настройте HTTPS в существующем прокси. Направьте запросы к `/miniapp/` и вложенным путям на `http://127.0.0.1:8098`, сохраняя путь. Если выбрали другой порт, подставьте его. Открывать локальный порт в интернет не требуется.

### Проверьте запуск

Откройте своего бота в Telegram и отправьте `/start`, затем `/admin` с указанного аккаунта. Если подключили домен, откройте веб-кабинет из меню бота.

```bash
sudo systemctl is-active bot-creator
```

Ожидаемый ответ — `active`. Мастер включает автозапуск через systemd. После проверки можно закрыть SSH. Повторно запускать установщик или выполнять ручную установку не нужно.

Конфигурация хранится в `/opt/bot-creator/.env`, базы и данные ботов — в `/opt/bot-creator/data/`. Перед переносом сохраните оба, включая скрытые файлы. Не публикуйте содержимое `.env`.

### Если что-то пошло не так

| Симптом | Что делать |
| --- | --- |
| `wget: command not found` | Выполните `sudo apt-get update && sudo apt-get install -y wget ca-certificates`, затем повторите команду установки. |
| `Unsupported installation path` | На чистом сервере запущен пакет обновления. Используйте [команду первой установки](#установка-на-чистый-сервер-ubuntu). Создавать каталог вручную не нужно. |
| Каталог или служба уже есть | Проверьте `sudo systemctl status bot-creator --no-pager`. Сохраните данные и конфигурацию, прежде чем продолжать. |
| Бот не отвечает | Посмотрите последние события командой `sudo journalctl -u bot-creator -n 50 --no-pager`. Перед отправкой лога в поддержку скройте токены и ключи. |
| HTTPS не подтверждён | Проверьте DNS, порты 80 и 443 и настройки прокси. Если мастер установил Caddy, проверьте `sudo systemctl status caddy --no-pager`. |

## Ручная установка из исходников

Этот способ подходит для разработки или собственного окружения. Если вы уже прошли мастер, пропустите этот раздел.

### 1. Клонировать репозиторий

```bash
git clone https://github.com/svod011929/bot-creator.git
cd bot-creator
```

### 2. Установить зависимости

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Настроить окружение

Скопируйте `.env.example` в `.env` и заполните значения локально. Файл `.env` в репозиторий не коммитится. Токены, ключи и секреты вебхуков нельзя публиковать в чате и в git.

```bash
cp .env.example .env
```

Минимум для запуска: `BOT_TOKEN` и `ADMIN_IDS`. Остальные переменные подключают платежи, источники, вебхуки и тарифы.

### 4. Запустить

```bash
python -m creator
```

Или только сборка и проверка шаблонов, без обращения к Telegram:

```bash
python -m creator --dry-run
```

## ⚙️ Переменные окружения

Ниже только **имена**. Значения задаются в локальном `.env`, в репозитории их нет.

### Основные

| Переменная | Назначение |
| --- | --- |
| `BOT_TOKEN` | Токен бота-конструктора |
| `ADMIN_IDS` | Telegram ID администраторов |
| `ADMIN_URL` | Ссылка на администратора в «Информации» |
| `CHAT_URL` | Ссылка на чат конструктора |
| `CHANNEL_URL` | Ссылка на канал конструктора |
| `CHANNEL_CHAT_ID` | Числовой ID канала (для закрытых ссылок) |
| `CHAT_CHAT_ID` | Числовой ID чата (для закрытых ссылок) |
| `DATA_DIR` | Каталог данных и баз |
| `LAUNCH_DATE` | Дата запуска, если нужна в интерфейсе |
| `LOG_LEVEL` | Уровень логов |
| `CHILD_RUNTIME` | `process` или `shared` |

### Веб-кабинет и оформление

Для Mini App задайте `MINIAPP_URL` и `MINIAPP_PORT` и настройте HTTPS с обратным прокси на локальный порт. Значение порта `0` отключает кабинет. Вход осуществляется из Telegram. Для использования Premium-эмодзи укажите `CREATOR_BOT_OWNER_ID` в локальном `.env`.

### Тарифы

`PRICE_CLICKER`, `PRICE_REFBOT`, `PRICE_STARBOT`, `PRICE_MICROTASKS`, `HOSTING_DAY_PRICE`, `START_HOSTING_DAYS`, `VIP_PRICE`, `REF_PERCENT`, `RESALE_FEE_PERCENT`

Их же можно менять в админке, на экране «Цены и тарифы».

### Платежи и выводы

`LAVEPAY_API_KEY`, `LAVEPAY_BASE_URL`, `LAVEPAY_WEBHOOK_SECRET`, `LAVEPAY_WEBHOOK_HOST`, `LAVEPAY_WEBHOOK_PORT`, `WITHDRAW_APPROVER_ID`, `WITHDRAW_METHODS`, `CHILD_LAVEPAY_PAYOUTS`, `CHILD_LAVEPAY_PAYOUTS_AUTO`, `CHILD_LAVEPAY_DAILY_LIMIT_RUB`, `OWNER_PAYOUT_KEY`

### Источники трафика и показы

`TGRASS_FACTORY_TOKEN`, `TGRASS_OWNER_ID`, `TGRASS_OWNER_USERNAME`, `TGRASS_HUB_API_KEY`, `TGRASS_BASE_URL`, `TGRASS_REWARD`, `TGRASS_MIN_USERS`, `PIARFLOW_TOKEN`, `PIARFLOW_HUB_API_KEY`, `PIARFLOW_BASE_URL`, `PIARFLOW_REWARD`, `PIARFLOW_MIN_USERS`, `MGRAM_PARTNER_API_KEY`

### Вебхуки

`WEBHOOK_PUBLIC_BASE`, `WEBHOOK_LISTEN_HOST`, `WEBHOOK_LISTEN_PORT`

## 🧪 Тесты

```bash
pip install -r requirements-dev.txt
pytest
```

Дополнительно в `requirements-dev.txt` есть Ruff. Тесты не ходят во внешние платёжные системы и не требуют боевых токенов.

## 🚢 Деплой

При обновлении действующего проекта сохраните резервную копию данных и конфигурации. Каталог `deploy/` содержит служебные файлы для стандартного окружения проекта. Перед запуском на другом сервере проверьте домен, пути и пользователя systemd. Изменения в GitHub сами по себе не запускают обновление сервера.

Краткие правила, без привязки к конкретной машине:

1. Держите `.env`, базы и логи вне git. В публичный репозиторий попадает только пример с именами переменных.
2. Сравните переменные в своём окружении с `.env.example` и проверьте настройки интеграций.
3. Поставьте зависимости в виртуальное окружение и запускайте `python -m creator` через systemd или другой менеджер процессов.
4. Для многих дочерних ботов удобен `CHILD_RUNTIME=shared`.
5. Открывайте через прокси только настроенные маршруты вебхуков и Mini App.
6. Не переносите секреты конструктора в конфиги дочерних ботов и не публикуйте их в переписке.

## 👤 Автор

[svod011929](https://github.com/svod011929) · [KodoDrive](https://t.me/KodoDriveBio) · [@DDDDEVELOPER](https://t.me/DDDDEVELOPER)

<!-- kododrive-projects-block -->

## Проекты KodoDrive

Другие проекты автора: [профиль @svod011929](https://github.com/svod011929) · [Telegram](https://t.me/DDDDEVELOPER)

### VPN и инфраструктура

- [BuryatVPN — VPN-сервис + Telegram](https://github.com/svod011929/buryatvpn)
- [VPN Server Installer — VLESS + TLS](https://github.com/svod011929/vpn-server-installer)
- [3X-UI Auto Installer](https://github.com/svod011929/3x-ui-auto-installer)
- [AWG Bot Installer — AmneziaWG](https://github.com/svod011929/awg-bot-installer)
- [RemnaShop Installer](https://github.com/svod011929/remnashop-installer)
- [VPN Auto Installer — панели](https://github.com/svod011929/vpn-auto-installer)
- [VPNHubBot — Telegram VPN-бот](https://github.com/svod011929/VPNHubBot)

### Telegram и автоматизация

- [KDS Server Panel — SSH из Telegram](https://github.com/svod011929/KDS_Server_Panel)
- [Telegram → VK Poster](https://github.com/svod011929/telegram-to-vk-poster)
- [KDS Parser CryptoBot](https://github.com/svod011929/kds_parser_cryptobot)
- [Auction Bot](https://github.com/svod011929/auction-bot)
- [Invest Bot](https://github.com/svod011929/invest-bot)
- [Crypto Check Bot](https://github.com/svod011929/crypto-check-bot)
- [KodoRefStarsBot](https://github.com/svod011929/KodoRefStarsBot)
- [KodoStars](https://github.com/svod011929/KodoStars)
- **Bot Creator** ← ты здесь

### Магазины и финансы

- [KodoCashFlow](https://github.com/svod011929/KodoCashFlow)
- [Telegram Crypto Shop](https://github.com/svod011929/telegram-crypto-shop)
- [TalkProfit](https://github.com/svod011929/talkprofit)

### Сайты

- [KodoDrive Portfolio](https://github.com/svod011929/kododrive-portfolio)
- [kododrive.github.io](https://github.com/svod011929/kododrive.github.io)

<!-- /kododrive-projects-block -->
