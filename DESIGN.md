# DDDC Creator / Product design system

Mandatory for changes to Mini App UI, frontend, navigation and UX. Read this file, UI_RESOURCES.md and AI_RULES.md before work. Current baseline: Mini App 6G.4.2 — DDDC Obsidian Neon, built on 6G.4.1 Orbit and the full 6G.4 Finance Center. The owner-approved black/violet/green mobile reference takes precedence over previous visual directions. Preserve functionality and data, prefer the existing stack (HTML/CSS/JavaScript served by aiohttp), and do not install new runtime tools without a concrete reason. This is a working product, not a landing page.

## Product direction

DDDC Creator is a workspace for owners of Telegram bots and authorized platform administrators. Brand: three overlapping D traces and a C core; wordmark DDDC Creator. The visual language is Obsidian Black, Electric Violet and carefully localized Neon Green. The primary theme is Obsidian Neon; Pearl Violet is a separate lavender/pearl theme. The loading identity and native chrome follow this vocabulary; operational screens favor legibility and honest data. Financial, health and process statuses must not be exaggerated. Use a static atmospheric mesh, subtle grain, bespoke wave linework and green corner light on the wallet; no generic gradients on every surface, decoration in every card, gratuitous shadows, emoji substituting for UI icons, giant headlines, fake numbers, false success, or hidden functionality. Existing template labels in a Telegram preview must remain faithful to actual bot text.

## Semantic tokens (source of truth: creator/miniapp_static/style.css)

| Token group | Pearl Violet | Obsidian Neon | Purpose |
|---|---|---|---|
| bg / panel / surface-top | #f4f1f8 / #fcfaff / #ece6f4 | #08080c / #101017 / #1d1926 | canvas / content / controls |
| text / muted | #21192c / #655b73 | #f5f3fa / #b0a9bf | primary and secondary text |
| accent / accent-soft / accent-text | #6d28d9 / #eadefb / #5c239b | #c084fc / #34204f / #e1c4ff | focus, selection, links |
| primary / primary-text | #6d28d9 / #fff | #6d28d9 / #fff | principal action |
| good / bad / warn | #096d4e / #a62e50 / #85530e | #39ff88 / #fb7185 / #fbbf24 | semantic status (always add text) |
| border / control-border | #ded4e8 / #8e7c9e | #30263e / #796988 | divider / interactive boundary |

Use Inter where installed, then native system font fallback. Do not fetch web fonts or bundle host font files. Body 15 px equivalent, labels 12-13, section headings 18, main headings 23-38, balance 28-56. Use rem units for text scaling, tabular figures and wrapping for long amounts. Spacing scale 4/8/12/16/20/24/32 px; control radius 14, surface 22, hero 27 (20 on phones). Touch targets at least 44 CSS px for buttons and form controls; no focus suppression on interactive elements. The palette is deliberately dark-first, approximately 80% black, 15% violet, 5% green as a visual direction, not a measured ratio. Green indicates activity/success or a local secondary brand accent, never all actions. The wallet is a branded dark bank-card material even on Pearl Violet. Keep white-on-purple labels readable; place hot edge highlights away from text.

Surface vocabulary: base (`--panel`), elevated (`--surface-elevated`), status (`--surface-status`), wallet (`--wallet-fill`, `--wallet-edge`), interactive (`--project-green`, `--project-violet`), navigation/glass (`--nav-fill`), and primary/secondary/danger/success/quiet actions. Use one focal surface per section, calm neutral tables and forms, colored edge light only for priority actions. The native form controls, safe confirmation routes, semantic status labels and actual server data remain authoritative.

## Layout and components

- One visual hierarchy per screen. Home: black/violet wallet with green corner, segmented SVG status donut with counts and compact legend, two material-differentiated project actions; no duplicate operating metrics; desktop >=1024 uses a two-column dashboard. Differentiate hero surfaces, grouped metrics, lists and forms. Avoid nested decorative cards. Keep monetary amount, withdrawable amount and earnings distinct.
- Reuse `panel`, `metrics`, `kv`, `button`, `table`, `filters`, `navigation`, `navMark` and specialized studio/analytics components. On narrow screens, tables become labeled rows with semantic table roles; keep every data column. Long identifiers can wrap. Keep data as textContent, not HTML injection.
- Mobile/tablet <=900 px: floating bottom owner tabs, moving violet icon capsule for selection; admin tabs in two rows, never horizontal scrolling. Desktop sidebar otherwise. Native BackButton if supported; otherwise local back control. A confirmation back action is cancel, not submit. Keep draft restoration and explicit server confirmation. MainButton is not duplicated on screens with existing confirmation and custom navigation.
- Respect both device safe area and Telegram content safe area. Use viewport stable height with 100dvh fallback; reserve actual navigation height when ResizeObserver is available. While editing inputs on a narrow device, hide the bottom navigation and restore on blur. Keep Telegram gestures intact. Fullscreen is user-initiated only and version-gated, not automatic. Native theme scheme takes precedence until explicit session override; validated themeParams background is fallback; branded palettes retain contrast, native chrome is synchronized on supported versions. Glass uses an opaque-enough fallback without blur. At short heights keep safe scrolling rather than cutting text or data. The user theme preference is session-scoped, not a server setting.
- Meaningful motion: 120 ms controls, 220 ms selection, 260 ms route entry, 420 ms status reveal; ease-out curve, transform/opacity, no decorative blocking. Splash follows real request status; failsafe 6.5s in JS / 8s in CSS. DDDC emblem/energy orbit remains only on splash, with fewer moving layers. Honor reduced motion. Reveal changed exact balance with a brief animation; do not animate numeric values into misleading figures or repeat mutating actions. Use haptics only on supported clients for navigation and confirmed success.
- Default, hover (pointer only), focus, pressed, disabled, busy, skeleton, empty, error, success, offline and no-results states are required where applicable. Confirmation routes use elevated panels, not a new untested modal transaction mechanism; success feedback uses the existing live status region. Keep previous private data cleared on denial or failure; retry is explicit; never automatically retry mutations. Never imply success if an operation is unconfirmed. Keep existing server-side initData verification and permissions intact.

## Accessibility and engineering gate

Target WCAG 2.2 AA where applicable: normal text >=4.5:1, controls >=3:1 where relevant, visible focus, labels, correct heading order, keyboard access, semantic states, no color-only meaning. Check 320/360/375/390/414/430/768/1024/1440 CSS px, both themes, long values, text enlargement, offline and reduced motion. Browser fixtures may use synthetic data only in tests; production always uses authenticated API data. Device-specific Telegram checks must be verified on actual Android, iOS and Desktop separately; browser emulation is not proof of those clients.

## Required workflow

1. Read project rules/design/resources; audit actual current interface and architecture.
2. Select relevant references and components, not every dependency. Document what was actually inspected/used and what remains unavailable.
3. Plan content, interaction, accessibility, data ownership and failure states; develop within current stack.
4. Open in a real browser, inspect screenshots, test widths/themes/states, repair visual and functional defects, and repeat.
5. Record an evidence-based self-audit (0-10) for aesthetic, premium feel, originality, usability, typography, composition, colors, components, motion, adaptation, accessibility, performance, Telegram integration and user-flow completeness. Aim for 9+, but never inflate scores or claim certification.
6. Update CHANGES.md and design docs. Ship one cumulative self-contained SH: disk/inode checks, targeted tests and Ruff before downtime, isolated QA on main disk, backup, health check, safe code rollback; full suite in CI. Keep bnbb.tech/miniapp/, SSL, proxy, data and finance intact unless specifically needed. No browser/AI skill dependencies on production.

Draft guard: changing the studio layout, order or page text marks the draft dirty; back, nav, mode, refresh and web close require discard confirmation. Telegram closing confirmation is enabled while dirty on supported clients. Explicit discard/cancel/publication remain separate. This does not create persistence across closed sessions.

### Platform Settings Center (6G.5)

Три компактные вкладки на Elevated Card. Тарифы и правила сгруппированы по смыслу, значения справа с табличными цифрами. Состояние интеграции передаётся текстом, не только цветом. Используются общие токены Obsidian Neon / Pearl Violet и стандартные защищённые экраны подтверждения. Новых внешних шрифтов, иконок или runtime-зависимостей нет.

### Security Center (6G.6)

Reuse existing settings tabs, semantic tokens, cards, and confirmation component. Keep the six primary admin navigation entries; expose Security from Settings and Control Center. Show unknown/stale observations distinctly from successful/failed states. Use compact labelled checkboxes, explicit deadlines, fixed audit labels and mobile-safe pagination. No secrets, raw error text or decorative live polling.
