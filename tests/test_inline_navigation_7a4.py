"""Inline-only menus and private navigation through the real Telegram dispatcher."""
import ast
from pathlib import Path

import pytest
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup, ReplyKeyboardRemove

from child.__main__ import build_dispatcher
from child.core import BTN_ADMIN, BTN_HOME, BTN_PROFILE, ChildApp
from child.files import write_config
from child.inline_nav import menu_callback
from creator.keyboards import main_kb
from tests.conftest import cb_update, msg_update


@pytest.mark.parametrize('template', ['clicker', 'refbot', 'starbot', 'microtasks', 'digishop'])
async def test_child_menu_inline_and_clickable(template, tmp_path, bot, session):
    write_config(tmp_path, {'token': '42:TEST', 'template': template, 'owner_id': 1, 'username': 'kid_bot'})
    app = ChildApp(tmp_path)
    dp = build_dispatcher(app)
    uid = 10
    app.db.upsert_user(uid, None, "Legacy", None)
    try:
        await dp.feed_update(bot, msg_update(uid, '/start'))
        home = session.of(SendMessage)[-1]
        assert isinstance(home.reply_markup, InlineKeyboardMarkup)
        buttons = {b.text: b.callback_data for row in home.reply_markup.inline_keyboard for b in row}
        if "☰ Ещё" in buttons:
            await dp.feed_update(bot, cb_update(uid, buttons["☰ Ещё"]))
            more = session.of(EditMessageText)[-1].reply_markup
            buttons.update({b.text: b.callback_data for row in more.inline_keyboard for b in row})
        assert BTN_ADMIN not in buttons and buttons[BTN_HOME] == menu_callback(BTN_HOME)
        assert all(len(value.encode()) <= 64 for value in buttons.values())
        assert len([m for m in session.of(SendMessage) if isinstance(m.reply_markup, ReplyKeyboardRemove)]) == 1
        await dp.feed_update(bot, cb_update(uid, buttons[BTN_PROFILE]))
        assert 'Профиль' in session.texts()[-1]
        await dp.feed_update(bot, cb_update(uid, buttons[BTN_HOME]))
        assert isinstance(session.of(SendMessage)[-1].reply_markup, InlineKeyboardMarkup)
        assert len([m for m in session.of(SendMessage) if isinstance(m.reply_markup, ReplyKeyboardRemove)]) == 1
        await dp.feed_update(bot, cb_update(uid, menu_callback(BTN_ADMIN)))
        assert not any('Панель владельца' in text for text in session.texts())
        session.clear()
        await dp.feed_update(bot, cb_update(uid, buttons[BTN_PROFILE], chat={'id': -100, 'type': 'group'}))
        assert not session.of(SendMessage) and not session.of(EditMessageText)
        await dp.feed_update(bot, msg_update(1, '/start'))
        assert BTN_ADMIN in {b.text for row in session.of(SendMessage)[-1].reply_markup.inline_keyboard for b in row}
        assert not any(isinstance(getattr(m, 'reply_markup', None), ReplyKeyboardMarkup) for m in session.requests)
    finally:
        await dp.storage.close()
        await app.close_gates()
        app.db.conn.close()


def test_creator_main_menu_inline():
    for admin in (False, True):
        kb = main_kb(admin)
        assert isinstance(kb, InlineKeyboardMarkup)
        callbacks = {b.callback_data for row in kb.inline_keyboard for b in row}
        assert {'home:create', 'home:bots', 'home:cabinet', 'hub:more', 'ad:home'} <= callbacks
        assert ('a:main' in callbacks) == admin


def test_only_native_chat_picker_uses_a_temporary_reply_keyboard():
    root = Path(__file__).resolve().parents[1]
    for folder in ('child', 'creator'):
        for path in (root / folder).rglob('*.py'):
            source = path.read_text(encoding='utf-8')
            if path == root / 'creator' / 'handlers' / 'subscription.py':
                # Telegram request_chat is only available on a reply keyboard.
                picker = next(node for node in ast.parse(source).body
                              if isinstance(node, ast.FunctionDef) and node.name == 'picker')
                assert source.count('ReplyKeyboardMarkup') == 2  # import and one call
                assert ast.get_source_segment(source, picker).count('ReplyKeyboardMarkup(') == 1
            else:
                assert 'ReplyKeyboardMarkup' not in source, str(path.relative_to(root))

    from creator.handlers.subscription import picker as chat_picker

    keyboard = chat_picker({})
    assert keyboard.one_time_keyboard
    assert [b.request_chat.chat_is_channel for b in keyboard.keyboard[0]] == [True, False]
    assert len(keyboard.keyboard) == 2 and [b.text for b in keyboard.keyboard[1]] == ['/cancel']
