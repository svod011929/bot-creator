# Mini App 6F.1 / Premium UI & Native UX

## Scope and audit of 6F

The existing Mini App has owner/admin routes, authenticated requests, runtime commands, design publication and analytics. Previous CSS layered 6A, 6C, 6D, 6E and 6F overrides; cards shared similar gradients/radii, the header used several text buttons, balance and withdrawal eligibility had equal visual weight, mobile financial/admin tables needed horizontal scrolling, and Telegram-specific integration largely relied on ready/expand and theme selection. DESIGN.md/UI_RESOURCES.md did not exist in the exact 6F payload. The release creates both, retains AI_RULES.md and previous business functionality, and consolidates visual styles. No new dependencies, fonts, videos, external icons, third-party scripts or framework migration.

## Changed components

- `creator/miniapp_static/index.html`, `style.css`, `app.js`: branded design tokens, theme, header and responsive nav, wallet hero, grouped metrics, responsive labeled tables, SVG icons, status and loading states, reduced motion, safe area and stable viewport, keyboard-aware nav, fullscreen/back/haptic integrations, offline status, draft navigation warning. Existing API calls, server confirmation nonces and API scope retained.
- `creator/handlers/common.py`: version text only.
- `tests/test_miniapp_brand.py`, `tests/test_release_updater.py`: brand/static integration, semantic palette contrast, targeted QA gate.
- `deploy/update_release.py`, `deploy/release_manifest.json`: cumulative release, exact 6F light gate, previous targeted gate for earlier installations, rollback-safe 6F runtime. No full test suite on VPS. Backup and health checks preserved.
- `DESIGN.md`, `UI_RESOURCES.md`, `README.md`, `CHANGES.md`, this report.

## Visual audit (self-assessment, not an external certification)

| Criterion | Score /10 | Evidence and remaining gap |
|---|---:|---|
| Visual aesthetics | 8.5 | Inspected actual mobile and desktop screenshots; calmer surfaces and stronger wallet hierarchy. Product is still a utilitarian dashboard. |
| Premium feel | 8.5 | Grouped metrics, fewer gradients, restrained color, compact header. No real-device visual review. |
| Originality | 8 | Retained own DDDC monogram; native system font and familiar dashboard patterns are intentional. |
| Usability | 9 | Owner/admin routes, back/cancel, keyboard focus, draft warning, explicit actions exercised. |
| Typography | 9 | Rem scale, numeric alignment, 125% root text checks; extreme text zoom and other languages not exhaustively audited. |
| Composition | 9 | Second iteration moved icons to brand row and compacted desktop home to two columns; clear mobile flow. |
| Color consistency | 9 | Semantic palette tested for text 4.5:1 and control boundaries 3:1 on selected combinations. |
| Component consistency | 8.5 | Shared styles and primitives; complex editor and admin settings still have feature-specific patterns. |
| Motion | 8.5 | Short transform/opacity transitions, motion reduction, splash tied to loading. No device frame-time profiling. |
| Adaptation | 9 | Ten top-level routes in both themes across 320/360/375/390/414/430/768/1024/1440, with 125% text at 320. Studio and analytics also tested at nine widths; no horizontal page overflow. |
| Accessibility | 8 | Visible focus, roles, labels, contrast tests, native controls, reduced motion. No complete screen-reader/WCAG 2.2 audit. |
| Performance | 8.5 | Native CSS/JS and zero additional dependencies; no device profiling or network/Lighthouse certification. |
| Telegram integration | 8 | Simulated SDK verified back, fullscreen, haptic, safe areas, input focus and fallback. Real Android/iOS/Desktop not run. |
| Flow completeness | 8.5 | Launch/cancel, studio publish/restore, analytics date and period, admin overview and lists tested. No complete E2E for every existing admin mutation. |

Target is 9+; scores below target are explicit follow-up work, not claimed compliance. Browser fixtures run actual application JS with real SQLite/HTTP server handlers through a Playwright binding; Telegram SDK is simulated. Screenshots are test data only. No actual user records in screenshots.

## Actual checks and deployment

Local browser harnesses: Chromium owner/admin matrix, native mock controls and fallback, actual synthetic process launch/cancel, studio publication/restore and dirty-navigation refusal, analytics charts/period/negative values. Node syntax; local targeted pytest (see release changelog); Ruff and full pytest unavailable due to missing aiogram/Ruff in this environment. Five template tests skip locally. The VPS installer executes Ruff, syntax, a targeted suite and isolated dry run before downtime, then cold backup, install, service and loopback/public health checks. Exact 6F source uses a shorter UI+critical finance subset; earlier recognized sources use cumulative targeted checks. It does not modify SSL, DNS or proxy. If health fails, safe code rollback policy is retained; no automatic rewind of live financial DB after new code has started. No live VPS installation or real Telegram client validation in this session.

Install: `sudo bash update_6f_premium.sh`. For integrity only: `bash update_6f_premium.sh --check`. After success reopen `/web` to fetch new assets. Target `https://bnbb.tech/miniapp/` remains unchanged.


## 6F.2 deployment hotfix

The 6F.1 VPS installation was blocked before downtime by one Ruff I001 in `creator/miniapp_analytics.py`. Corrected import ordering, bumped release/cache markers, and retained every original deployment gate. No schema, financial, or design behavior changes. Use `sudo bash update_6f_premium_fix.sh` directly from 6E. The 6F.1 instructions above are historical.
