# 7A.2 — Smart Sponsor Rotation

Base: 7A.1. Only TGrass and PiarFlow are eligible for sponsor rotation. MGRAM remains broadcast-only. No retirement or finance rules are reversed.

## Routing policy

- One network and at most five sponsor links per batch; initial network distributed by Telegram user ID parity. After a successful batch, the next cycle prefers the other network. When a provider has no usable offers, returns an invalid response, expires or is unavailable, the other configured provider is tried at most once in the same decision. Only approved/configured networks participate.
- Existing provider callbacks remain valid. A stale callback from another network does not replace the active batch. Manual owner-channel confirmation cannot bypass the sponsor gate. The owner exemption is unchanged.
- New `sponsor_rotation` table per child database: next network, active network, pending offers, expiry and cooldown. No changes to existing ledger or balance tables. Batches persist for up to 30 minutes across normal restart. On temporary outage the alternate may be selected; previously shown and completed rows are preserved for provider reconciliation. If neither network can serve, access is allowed temporarily and the original pending batch is retained if still valid.
- Success cooldown 10 minutes, empty 5 minutes, errors 2 minutes. Transient transport/auth/rate-limit/upstream failures trigger a 30-second per-provider, per-child backoff. Four concurrent calls per provider per child, 64 fixed per-user lock stripes. These are conservative defaults, not user-editable settings in this release. No forced reset of upstream offer inventories.
- Both documented limit fields are sent (`offers_limit`, `max_sponsors`). Original links and deep-link parameters are preserved. Identical and clearly equivalent public Telegram URLs are deduplicated within the batch; known TGrass channel IDs are also used. Distinct private invite URLs cannot reliably be resolved to the same channel without a common identity. Independent network accounting is not merged and cross-network duplicate channels in separate cycles are not universally identifiable.

## Confirmation and accounting

TGrass still uses `/offers` for status and `/check` for individual confirmations; no new offer can join an active batch. Only displayed offers are recorded as shown, expired offers are not credited, and a valid explicit fraud flag is still required. PiarFlow checks only pinned links; omitted/unknown statuses do not count as complete. `not_counted` remains nonpayable. Provider-specific UNIQUE constraints and creator financial settlement logic are unchanged. Existing unsubscribe reset markers are retained and prioritized when a new batch is needed; a failed refresh does not consume the marker.

## Validation and rollout

Official reference: https://tgrass.space/integration and https://piarflow.com/api-docs (public documentation; no live account/API key used). Offline run: 350 passed, including 30 new router and real local HTTP-adapter cases. The new two-network aiogram dispatcher regression, existing TGrass/PiarFlow dispatcher tests, subscription tests, Ruff and dry-run remain mandatory on the VPS before service stop because this environment lacks aiogram and Ruff. Verify production offer availability independently; no network can guarantee inventory when both have no eligible offers. No live VPS deployment performed.

Rollback to 7A.1 is code-only safe for the additive routing table. Preserve financial rows and the normal cold backup. Subsequent 7A.3 voluntary task center and 7A.4 analytics are not part of this release.

## 7A.2.1 — Release marker fix

The original 7A.2 deployment gate expected a new HTML release marker, but the index still carried 7A.1. The real loopback HTTP health test correctly rejected it before any service stop. Synchronize the title, footer and asset cache-busting versions with 7A.2.1; the brand test now derives its expected release from the updater. No change to rotation, database schema, ledger, rollback or health validation. The normal QA gate remains mandatory.

Offline fix validation: 169 focused tests and 618 additional passed, 5 skipped; four pre-existing legacy Boostly tests still expect an active retired provider (reproduced before the fix). The targeted archived financial tests passed. Aiogram and Ruff remain mandatory on the VPS; the complete deployment gate has not been run locally.
