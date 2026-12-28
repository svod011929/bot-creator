# 7A.1 — TGrass API and provider retirement

Base: 6H.4.1. Active advertising networks: TGrass and PiarFlow only. MGRAM Partner API remains for paid broadcasts. LavePay and existing payment flows are unchanged.

## Retirement and data retention

- Boostly polling, hub proxy, bot gate, applications, live tariff and key controls, and network diagnostics are disabled. The obsolete proxy entry points cannot start listeners. Historical reward processing/parser code and database tables remain for audit; no background process calls them. Old configuration fields are ignored. Old callback buttons answer with an unavailable notice.
- Pulsar Ads keys and the placeholder promotion screen are removed. No active Pulsar runtime was present in the base.
- MGRAM task hub auto-registration, task proxy, task settings and completion callbacks are retired; MGRAM Partner API broadcast registration is unchanged.
- Historical rows, financial transactions, balances, credentials on disk, and configuration are retained. Boostly held/unpaid amounts are frozen pending reconciliation; they are neither automatically released nor deleted. Historic amounts may remain visible in finance/archive views. Do not remove historical database tables or run settlement against unverified data.

## TGrass

Official documentation: https://tgrass.space/integration (recent indexed copy checked 2026-12-13; no real API key used). Single-day statistics supports legacy object and new one-row array. Range statistics supports 1–30 days, inclusive, validates every day and shows 7/30-day totals in the admin bot card. Old servers returning a single-day response for a range are rejected rather than displayed as a misleading total.

Completion requires explicit subscribed status and a boolean fraud indicator. Malformed offer records are not rewarded. Child databases retain raw validated decimal observed_price on shown/done records. It is not a ruble amount or owner reward. The existing reward rates and payout rules are unchanged. The unsubscribe endpoint rejects TGrass completion payloads without unsubscribe status; supported cancellation reasons are stored on new penalties. These are additive nullable columns, compatible with the previous reader/writer code.

7A.2 (sponsor routing), 7A.3 (voluntary tasks/reset/completion webhooks), 7A.4 (analytics) remain separate stages. Provider accounts have not been queried. Full Telegram-dependent regressions require the pinned dependencies; predeploy gate includes real dispatcher tests, Ruff, target finance tests and dry-run, before stopping production. Local tests run with --noconftest because aiogram and Ruff are unavailable; they include DB, archived financial invariants, HTTP fixtures, release planning, statistics and retirement. Old transport-only tests of the retired integrations are not part of the deployment gate.
