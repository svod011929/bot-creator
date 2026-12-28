"""Actual aiogram method objects and request middleware, using an offline transport."""
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from child.files import write_config
from child.premium_emoji import NEGATIVE_TTL, PremiumEmoji, install_child, premium_changes


def user(uid, premium):
    return SimpleNamespace(id=uid, is_premium=premium, is_bot=False)


def request(chat_id=9):
    return SendMessage(chat_id=chat_id, text='<b>⭐ Баланс</b>', parse_mode='HTML',
                       reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                           InlineKeyboardButton(text='✅ Проверить', callback_data='check'),
                           InlineKeyboardButton(text='🔗 Ссылка', url='https://example.com'),
                       ]]))


async def test_owner_only_and_original_method_unmodified(bot, session, tmp_path):
    write_config(tmp_path, {'owner_id': 1})
    state = install_child(bot, tmp_path)
    state.observe(user(99, True))
    original = request()
    await bot(original)
    assert session.of(SendMessage)[-1].text == original.text
    state.observe(user(1, True))
    await bot(original)
    result = session.of(SendMessage)[-1]
    assert '5438496463044752972' in result.text
    btn = result.reply_markup.inline_keyboard[0][0]
    assert btn.model_dump()['icon_custom_emoji_id'] == '5206607081334906820'
    assert btn.text == 'Проверить' and btn.callback_data == 'check'
    assert result.reply_markup.inline_keyboard[0][1].url == 'https://example.com'
    assert original.reply_markup.inline_keyboard[0][0].text == '✅ Проверить'
    state.observe(user(1, False))
    await bot(original)
    assert session.of(SendMessage)[-1].text == original.text
    state.observe(user(1, True))
    write_config(tmp_path, {'owner_id': 2})
    await bot(original)
    assert session.of(SendMessage)[-1].text == original.text


async def test_rejected_custom_emoji_retries_original_only(bot):
    now = [5.0]
    state = PremiumEmoji(lambda: 1, clock=lambda: now[0])
    state.observe(user(1, True))
    calls = []
    original = request()

    async def transport(_bot, method):
        calls.append(method)
        if 'tg-emoji' in method.text:
            raise TelegramBadRequest(method=method, message='Bad Request: CUSTOM_EMOJI_INVALID')
        return True

    assert await state(transport, bot, original)
    assert len(calls) == 2 and calls[-1] is original
    await state(transport, bot, original)
    assert len(calls) == 3 and calls[-1] is original
    now[0] += NEGATIVE_TTL + 1
    await state(transport, bot, original)
    assert len(calls) == 5


async def test_network_failure_does_not_duplicate(bot):
    state = PremiumEmoji(lambda: 1)
    state.observe(user(1, True))
    calls = []

    async def transport(_bot, method):
        calls.append(method)
        raise TelegramNetworkError(method=method, message='timeout')

    with pytest.raises(TelegramNetworkError):
        await state(transport, bot, request())
    assert len(calls) == 1


async def test_channel_and_inline_edits_are_not_rewritten(bot):
    state = PremiumEmoji(lambda: 1)
    state.observe(user(1, True))

    async def transport(_bot, method):
        return method

    for original in (request(-100123), EditMessageText(inline_message_id='x', text='⭐', parse_mode='HTML')):
        assert await state(transport, bot, original) is original


def test_explicit_entities_and_non_html_untouched(bot):
    m = SendMessage(chat_id=1, text='⭐ *x*', parse_mode='Markdown')
    assert not premium_changes(bot, m)
