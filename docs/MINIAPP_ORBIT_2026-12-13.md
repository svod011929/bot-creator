# DDDC Orbit — Premium Digital Workspace (6G.4.1)

## Design
- Midnight: graphite/navy, blue/violet ambient light and dark layered surfaces. Pearl: cool porcelain, pale blue depth, softer shadows. Both use a static mesh and small grain tile, not animated background video.
- Signature DDDC orbital contours on sapphire wallet. Actual balance and withdrawable sum, animated reveal on change, no invented intermediate amount. Donut of recorded bot states, with textual counts and explicit DB-status caveat.
- Compact header, mode selector, icon-capsule active nav, safe-area-aware floating mobile bar and desktop rail. Shared visual primitives for lists, forms, confirmations, loading, errors, analytics, studio, earnings, CRM and settings.
- Admin overview has asymmetric KPI hierarchy; client and bot identity treatments; finance chart shows exact reported amounts and distinguishes partial and unknown data. No changes to calculation, settlement, authorization or routes.

## Validation
- Initial regression: 279 passed; final targeted regression: 152 passed (overlapping suites, not summed). Full CI not executed; Ruff and aiogram-dependent tests remain mandatory on VPS.
- Chromium/Playwright: both themes, 17 primary screens at 390 and 1440 CSS px; overview/admin at 320/360/375/414/430/768/1024, plus 125% text on 320. Final recheck at 320, 390, 1440. Theme switch, navigation, horizontal overflow, JS errors and API errors checked. Browser uses actual frontend and authenticated test aiohttp API via bridge; synthetic data only. Editor fixture rows substituted because aiogram is absent. Native Android/iOS/Desktop Telegram and real network/chrome/haptics still require device verification.
- Design sources: public catalogs and documentation listed in UI_RESOURCES.md; no installed external AI skills, no imported components. Local fonts with system fallback; no new runtime packages.
- Self-review (subjective, not certification): aesthetics 8, premium 8, originality 8, usability 8, typography 8, composition 9, colors 8, components 8, motion 8, adaptation 9, accessibility 8, performance 8, Telegram integration 7 (device verification pending), user-flow coverage 8. Improvements after first screenshots: more distinct admin KPIs, reduced finance heading duplication, grouped chart and identity hierarchy. Full accessibility audit and on-device performance profiling remain outstanding.

## Installation
`sudo bash update_6g4_premium.sh`

Install over recognized releases including 6G.4. Existing installer checks disk/inodes, isolates targeted QA, validates dependencies and Ruff before downtime, then backs up, installs and checks health. Retains code rollback; does not blindly roll database back over later financial events. No migration introduced by Orbit. Domain, TLS/proxy and runtime config retained. Open a fresh /web button after successful installation.
