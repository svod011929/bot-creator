# UI resources / DDDC Creator

Required reading alongside DESIGN.md before frontend work. External tools are optional development references, not production dependencies. No claim of installing a skill, copying a component, reading private libraries or running an external audit unless it happened. Check source, compatibility, license and security before importing third-party code; do not run unreviewed install hooks or upload private code/data.

## Consulted in 6F.1 (public documentation / README)

- https://github.com/nextlevelbuilder/ui-ux-pro-max-skill : resilient text, compact controls, accessible focus and state, one semantic system. Applied to labeled controls, wrapping, rem type and viewport matrix.
- https://github.com/pbakaus/impeccable : anti-generic card stacks, gradients, critique/audit/iterate, document design rules. Applied to flat product surfaces and wallet/status hierarchy; no CLI or hook installed.
- https://github.com/Leonxlnx/taste-skill : visual direction, single system, real browser finish checks and iterative correction. Applied to own screenshots and matrix, not its scripts.
- https://github.com/emilkowalski/skills and https://animations.dev/ : purposeful easing/duration, reduced motion, mobile-native details, avoid animation everywhere. Applied with CSS, no course access or skills execution.
- https://github.com/vercel-labs/agent-skills : web guidelines including focus, accessible forms, semantic HTML, motion, touch, theme, numeric formatting. Used as review checklist; not installed.
- https://github.com/anthropics/skills and https://skills.sh/ : public catalogs opened; no skill installed/executed in this release.
- https://ui.shadcn.com/ and https://ui.shadcn.com/docs/theming : composable components and semantic tokens; no React/shadcn dependency.
- https://core.telegram.org/bots/webapps : version-gated BackButton, HapticFeedback, fullscreen, stable viewport, safeAreaInset/contentSafeAreaInset, theme and native chrome. Primary API authority; initData auth unchanged.
- https://docs.telegram-mini-apps.com/ and https://github.com/Telegram-Mini-Apps/tma.js : public platform/package pages consulted; no SDK migration.
- https://mobbin.com/ and https://www.saasframe.io/ : public reference catalog pages and dashboard patterns; no private design library access or individual screen reproduction. Apple HIG public index/Markdown opened (not a complete review): https://developer.apple.com/design/human-interface-guidelines/.

## Further approved references to assess when relevant (not reviewed or imported in this release)

Component patterns: https://21st.dev/ ; https://magicui.design/ ; https://ui.aceternity.com/ ; https://reactbits.dev/ ; https://motion-primitives.com/ ; https://kokonutui.com/ ; https://animate-ui.com/ ; https://www.cult-ui.com/ ; https://uiverse.io/ ; https://tweakcn.com/ .

Visual research: https://refero.design/ ; https://pageflows.com/ ; https://dribbble.com/ ; https://www.behance.net/ ; https://www.awwwards.com/ ; https://land-book.com/ . Study useful patterns from Apple, Linear, Stripe, Raycast, Revolut, Arc, Telegram and Vercel without cloning whole interfaces.

Motion and graphics: https://motion.dev/ ; https://gsap.com/ ; https://rive.app/ ; https://lottiefiles.com/ ; https://lucide.dev/ ; https://phosphoricons.com/ ; https://iconify.design/ ; https://www.fontshare.com/ ; https://www.realtimecolors.com/ ; https://recharts.org/ ; https://haikei.app/ .

MCP (not connected in 6F.1): https://github.com/21st-dev/magic-mcp ; https://ui.shadcn.com/docs/mcp ; https://github.com/microsoft/playwright-mcp ; https://github.com/upstash/context7 ; https://developers.figma.com/docs/figma-mcp-server/ . Local Playwright/Chromium was used instead. No external development packages or browser binaries shipped on VPS.

Additional platform resources: https://github.com/telegram-mini-apps-dev/TelegramUI ; https://github.com/Telegram-Mini-Apps ; https://m3.material.io/ . Review platform guidelines and compatibility as needed; existing official Telegram WebApp script remains the only external runtime script.

## Consulted in 6G.4.1 / Orbit

- Public Impeccable, taste-skill and UI/UX Pro Max documentation reviewed as design/audit guidance. The actual skills/CLIs were not available, installed or executed.
- Public Mobbin finance, dashboard and wallet pattern pages, 21st.dev navigation/animated tabs listings and Refero reference catalog reviewed for hierarchy, density, selection and component patterns. No private collection, exact screen clone or third-party component imported.
- Playwright/Chromium used with the real frontend, a synthetic SQLite database and authenticated aiohttp test API through a browser bridge. This is not a native Telegram client test. See docs/MINIAPP_ORBIT_2026-12-13.md.

## 6G.4.2 / Obsidian Neon

- Primary visual authority: the owner-provided mobile screenshot and Obsidian Neon specification; not an external UI clone. Prior Orbit documentation and MASTER principles retained for accessibility, layout and QA.
- Public Telegram Mini Apps documentation (https://core.telegram.org/bots/webapps), Impeccable (https://impeccable.style/), shadcn/ui theming (https://ui.shadcn.com/docs/theming), and Emil Kowalski skills public repository page (https://github.com/emilkowalski/skills) reopened. Applied semantic tokens, hierarchy, restraint and version-gated Telegram controls. No libraries, skill CLIs or MCP servers installed.
- Browser validation uses local Playwright and Chromium with signed synthetic fixture requests through the actual aiohttp Mini App API. No real Telegram or payment calls. Native device testing and unavailable AI design skills are not claimed.
