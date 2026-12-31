"""Static brand and accessibility contracts, without a browser dependency on VPS."""
import re
from pathlib import Path

from creator.miniapp import HEADERS
from deploy.update_release import RELEASE

ASSETS = Path(__file__).resolve().parents[1] / 'creator' / 'miniapp_static'


def test_brand_and_release_assets():
    html = (ASSETS / 'index.html').read_text()
    assert 'DDDC' not in html and 'DDDC' not in (ASSETS / 'app.js').read_text()
    assert 'id="creator-title"' in html
    assert f'<title>Креатор · Веб-кабинет {RELEASE}</title>' in html
    assert f'style.css?v={RELEASE}' in html and f'app.js?v={RELEASE}' in html
    assert f'<footer>Креатор · {RELEASE} ·' in html
    assert 'id="splash"' in html and 'class="splash" aria-hidden="true"' in html
    assert 'trace-one' in html and 'trace-two' in html and 'trace-three' in html
    assert 'mark-core' in html and 'id="notice" role="status"' in html
    assert 'https://telegram.org/js/telegram-web-app.js' in html
    assert 'unsafe-inline' not in HEADERS['Content-Security-Policy']


def test_motion_and_fallback_contract():
    css = (ASSETS / 'style.css').read_text()
    js = (ASSETS / 'app.js').read_text()
    assert 'prefers-reduced-motion:reduce' in css
    assert 'splash-failsafe' in css and '.splash.finished' in css
    assert 'setTimeout(dismissSplash, 6500)' in js
    assert 'if (!busy) dismissSplash()' in js
    assert 'view.setAttribute("aria-busy", String(busy))' in js
    assert 'view.querySelector(".skeleton")?.remove()' in js
    assert 'aria-hidden' in js and 'textContent' in js


def test_premium_native_fallbacks_and_design_tokens():
    html = (ASSETS / 'index.html').read_text()
    js = (ASSETS / 'app.js').read_text()
    css = (ASSETS / 'style.css').read_text()
    for key in ('back', 'fullscreen', 'offline', 'theme', 'refresh'):
        assert f'id="{key}"' in html
    for api in ('BackButton', 'HapticFeedback', 'isVersionAtLeast', 'themeParams', 'requestFullscreen', 'fullscreenChanged'):
        assert api in js
    for side in ('top', 'bottom', 'left', 'right'):
        assert f'--tg-safe-area-inset-{side}' in css
        assert f'--tg-content-safe-area-inset-{side}' in css
    assert '--tg-viewport-stable-height' in css and '--touch:44px' in css
    assert '.editing nav {display:none;}' in css
    assert 'wallet-hero' in js and 'd.balance' in js and 'd.available' in js
    assert 'navigator.onLine' in js and 'init_data:tg.initData' in js


def test_semantic_color_contrast():
    css = (ASSETS / 'style.css').read_text()
    light = re.search(r':root\s*\{([^}]+)\}', css).group(1)
    dark = re.search(r':root\[data-theme="dark"\]\s*\{([^}]+)\}', css).group(1)

    def luminance(value):
        color = value.lstrip('#')
        if len(color) == 3:
            color = ''.join(c * 2 for c in color)
        channels = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
        return sum(a * b for a, b in zip(linear, (.2126, .7152, .0722), strict=True))

    for block in (light, dark):
        tokens = dict(re.findall(r'--([\w-]+):\s*(#[0-9a-fA-F]{3,8})(?![0-9a-fA-F])', block))
        for fg, bg, minimum in (('text', 'bg', 4.5), ('muted', 'panel', 4.5), ('muted', 'bg', 4.5),
                                ('accent-text', 'accent-soft', 4.5), ('primary-text', 'primary', 4.5),
                                ('good', 'panel', 4.5), ('bad', 'panel', 4.5), ('control-border', 'panel', 3)):
            lo, hi = sorted((luminance(tokens[fg]), luminance(tokens[bg])))
            assert (hi + .05) / (lo + .05) >= minimum, (fg, bg)


def test_obsidian_data_driven_layout_and_theme():
    js = (ASSETS / 'app.js').read_text()
    css = (ASSETS / 'style.css').read_text()
    assert 'lastBalance!==d.balance' in js and 'd.balance??"Нет данных"' in js
    assert 'ring-segment' in js and 'stroke-dasharray' in js and 'd.running' in js and 'd.total' in js
    assert 'Number.isFinite(item.bar)' in js and 'item.known<item.total' in js
    assert 'admin-summary' in js and 'wallet-orbit' in js and 'project-grid' in js
    assert 'var(--safe-bottom)' in css and 'backdrop-filter:blur(16px)' in css
    assert '--mesh:radial-gradient' in css and 'prefers-reduced-motion:reduce' in css
    assert 'innerHTML' not in js and 'localStorage' not in js


def test_obsidian_material_contract():
    css = (ASSETS / 'style.css').read_text()
    js = (ASSETS / 'app.js').read_text()
    for token in ('#08080c', '#a855f7', '#39ff88', '--surface-status', '--mode-fill', '--project-green'):
        assert token in css
    assert 'obsidianArtwork' in js and 'Pearl Violet' in js
    assert 'project-bots' in js and 'project-catalog' in js
    assert 'data-owner-nav="true"' in css and '--nav-pos' in js
