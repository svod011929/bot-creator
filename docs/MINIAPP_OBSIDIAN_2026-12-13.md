# Mini App 6G.4.2 / Obsidian Neon

Cumulative visual release built directly on 6G.4.1 (Orbit). The owner-approved black/violet/green mobile reference is the primary art direction. No API, authentication, business logic, database, configuration, supervisor or payment implementation has been changed. The only Telegram handler edit is the version string.

## Design

The shared CSS tokens define Obsidian Neon and Pearl Violet. Obsidian has a nearly black mesh with localized violet and green light; Pearl uses pearl/lavender and muted emerald materials. Static grain, no external graphics, no added runtime package or web font. Inter is used when available, otherwise system UI. Wallet has a layered edge and original SVG wave art; amounts are rendered from the existing authorized API and no fabricated amounts are used. The exact changed balance is revealed rather than displaying fictitious intermediate amounts. Status segments use the actual returned counts, preserve zero and other states, and retain the notice that recorded statuses do not prove Telegram availability. Primary, secondary, danger, success and quiet treatments share semantic tokens. Project shortcuts use distinct green and violet surfaces. Compact mobile header, segmented mode selector, moving owner nav capsule, two-row admin navigation, desktop sidebar, cards, profile/CRM, finance, tables, forms, editor, notices, loading, errors and existing confirmations all use the same material vocabulary.

Native BackButton, theme parameters, safe area variables, viewport, haptic and fullscreen capability guards are preserved. The nav is hidden while editing on narrow viewports. No new overlay-based financial or runtime confirmation flow was introduced: existing explicit confirmation routes remain. Status feedback is an accessible live region; no new ephemeral notification queue. The native Telegram clients themselves are not available in the test environment.

## QA

Two visual correction passes: first shortened the header/wallet and identified clipped shortcuts at 390x694; then compressed the status-panel note and spacing, corrected the gradient edge and added gradient chart segments. Final desktop and mobile screenshots use synthetic SQLite data, signed requests to the real aiohttp API via a browser bridge, and Playwright/Chromium. 17 routes for each theme at 390 and 1440 widths; smaller and intermediate widths tested for home/admin and enlarged text at 320. Reference comparison is qualitative, not a pixel-match guarantee. Mobile native fonts and Telegram chrome may differ.

Local regression: 374 passed (Mini App/API, management, CRM, finance, analytics, runtime, financial reports and installer). JavaScript and Python syntax checked. Actual Ruff and aiogram-dependent tests are unavailable locally and remain mandatory pre-stop checks on VPS. No claim of full CI. Browser layout checks exercise both themes, route navigation, horizontal overflow, error notices and nav viewport bounds; they do not prove native Android/iOS/Desktop client behavior. Confirmation sheets were not replaced by a new modal architecture. No external skill installation or third-party code copied. Public design guidance sources are recorded in UI_RESOURCES.md.

## Install

`sudo bash update_6g4_obsidian.sh`

Optional offline package verification: `bash update_6g4_obsidian.sh --check`. Target is https://bnbb.tech/miniapp/; existing reverse proxy/TLS/DNS are not edited. Recognized releases and prior known file hashes are cumulative. The original deployment gate retains disk/inode checks, isolated QA, Ruff, targeted tests, cold backup, health check, and automatic rollback on failure. Orbit is now recognized as a code-only rollback-safe source. No database migration. Stop if preflight detects unknown local modifications. Full CI is separate from VPS deployment.
