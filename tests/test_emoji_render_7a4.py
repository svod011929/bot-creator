"""Pure renderer tests; no Telegram or optional dependencies."""
from child.emoji_render import CATALOG, button_icon, render_html


def test_catalog_ids_and_unicode_fallbacks():
    assert len(CATALOG) == 100
    ids = {item['custom_emoji_id'] for item in CATALOG.values()}
    assert len(ids) == 100 and all(isinstance(v, str) and v.isascii() and v.isdigit() for v in ids)
    assert all(item['fallback'] and item['label_ru'] for item in CATALOG.values())
    assert button_icon('⚙️ Настройки') == ('Настройки', '5341715473882955310')
    assert button_icon('⭐ Баланс') == ('Баланс', '5438496463044752972')
    assert button_icon('✅ Проверить') == ('Проверить', '5206607081334906820')


def test_html_safe_and_idempotent():
    original = '<b>⭐ Баланс</b> &amp; <a href="https://example.test/⭐">⭐</a> <code>⭐</code>'
    result = render_html(original)
    assert result.startswith('<b><tg-emoji emoji-id="5438496463044752972">⭐</tg-emoji> Баланс</b>')
    assert result.endswith(' &amp; <a href="https://example.test/⭐">⭐</a> <code>⭐</code>')
    assert render_html(result) == result


def test_no_partial_sequences_or_ambiguous_currency():
    text = '👍🏽 ❤️‍🔥 👨‍👩‍👧 1️⃣ ©'
    assert render_html(text) == text
    assert button_icon('⭐') is None
    assert button_icon('👤 Профиль')[0] == 'Профиль'
    assert button_icon('1. ⭐') is None
    assert button_icon('👍🏽 ОК') is None


def test_existing_markup_and_links_untouched():
    text = '<tg-emoji emoji-id="123">⭐</tg-emoji> <pre><code>🔒</code></pre> <a href="x&gt;⭐">⚡</a>'
    assert render_html(text) == text
    assert render_html('<b>⚡</b>').count('tg-emoji') == 2
