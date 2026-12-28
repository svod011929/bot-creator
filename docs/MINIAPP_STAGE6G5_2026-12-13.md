# 6G.5 — Platform Settings Center

База: накопительный Obsidian Neon 6G.4.2. Существующие API, финансовые расчёты и дизайн-система сохранены. Новых миграций БД нет. На рабочем VPS изменений не выполнялось.

## Интерфейс

`/web` → Админка → Настройки. Три вкладки: тарифы, допуск, интеграции. 19 действующих ключей из `Config.PRICE_KEYS` сгруппированы по назначению, 31 правило допуска из `platform_config` сохранено. Настроенные значения и источник показаны отдельно. Для интеграций показываются только факт наличия ключа/настройки и тип источника; секреты, маски, URL и сырые ошибки в браузер не передаются. Это не проверка API, авторизации поставщика или работы сети. Управление ключами остаётся в защищённых меню Telegram.

## Тарифы и финансовая безопасность

- Используется существующее `kv` (`price:<key>`); не создано второго хранилища. Web-редактор меняет 19 существующих цен, ставок, комиссий и порогов. Это финансово значимое действие: новые расчёты (в том числе будущий хостинг, выводы, начисления и новые счета) могут использовать новую настройку. Прошлые записи автоматически не пересчитываются этим редактором. Владелец должен проверить условия конкретного процесса до изменения.
- Деньги разбираются штатным `parse_rub` в целые копейки. Проценты ограничены 0–100; курс LavePay не ниже 1; целочисленные значения ограничены 9 цифрами. Нестандартные старые сохранённые значения нельзя менять/сбрасывать в вебе до проверки в Telegram.
- Используется существующий `/miniapp/manage`: `kind=tariff`, inspect, preview, confirm, cancel. Только главный администратор с подтверждённым initData. Одноразовый nonce, срок 5 минут, привязка к сессии, повторная проверка прав, журналной ревизии и фактического значения в транзакции. Одно изменение не включает других тарифов. Запись `kv` и `admin_actions` атомарны; Telegram-редактор сохраняет прежнюю семантику и теперь также пишет их в одной транзакции.
- Возврат конфигурации запуска удаляет override, применяя текущий env/default. Восстановление предыдущего override возможно только для новых структурированных записей и если текущая запись соответствует истории. Для старых записей Telegram показывается новое значение; предыдущее неизвестно и не выдумывается. Возврат не отменяет операции, выполненные во время действия тарифа.
- Политики допуска используют прежний сервис и прежнюю семантику. Ключи, права, выводы, балансы, расчёты и механизм выплат непосредственно не редактируются.

## QA и установка

`sudo bash update_6g5.sh` — накопительный установщик с проверками места, inode, контрольных сумм, распознаванием установленных релизов, изолированным QA, cold backup, health check, безопасным откатом. Проверки Ruff и целевые тесты обязательны до остановки сервиса. Полный CI отдельно. Использовать `bash update_6g5.sh --check` для проверки встроенного пакета без изменения сервера. При откате кода новые значения `kv` остаются в БД, как и другие данные; для отката тарифа использовать явный редактор. Домен bnbb.tech и настройки Caddy не меняются.


## 6G.5.1 - QA hotfix

The 6G.5 deploy gate could fail with HTTP 409 when test requests straddled a wall-clock second. The test helper re-signed Telegram initData each time, changing auth_date and the session hash. The actual Mini App keeps Telegram initData stable across a launch. The production session binding and tariff/CRM logic are unchanged.

- Test clients now capture one auth_date per simulated launch (settings and CRM). Tests intentionally exercising different sessions still generate separate signed data.
- New regressions cover a clock tick, rejection of a newly signed session, retention of the original draft and one-time confirmation.
- Version labels and offline installer manifest updated to 6G.5.1. No database migration or business logic change in this hotfix.
- Local targeted regression: 251 passed. Ruff, tests requiring aiogram, and actual VPS deployment remain to be verified by the mandatory installer QA. The existing deploy gate is retained and includes the new regression.

Install: `sudo bash update_6g5_fix.sh` directly over 6G.4.2 (or 6G.5 if already installed).
