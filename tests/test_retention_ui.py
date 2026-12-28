"""Opt-in routes through real child dispatcher and the fake Telegram session."""
from __future__ import annotations

from datetime import datetime

import pytest
from aiogram.methods import AnswerCallbackQuery, SendMessage

from child.files import read_config, write_config
from child.retention import DAY, TZ
from child.retention_ui import OWNER_OPEN, OWNER_SEGMENTS, USER_OFF, USER_OPEN, command_action, send_reminder
from child.workspace import GUIDES
from creator.engagement import read
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B, make
from tests.test_clicker_adventure_ui import last_screen


def actions(message):
    return [b.callback_data for row in message.reply_markup.inline_keyboard for b in row if b.callback_data]


def optin(app):
    return "ret:u:on:" + app.retention.current()[1].scope


@pytest.mark.parametrize("template", GUIDES)
async def test_profile_and_owner_routes_on_all_templates(tmp_path, bot, session, template):
    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(A, "/start"))
    await feed(msg_update(A, "/profile"))
    assert USER_OPEN in actions(last_screen(session))
    await feed(cb_update(A, USER_OPEN))
    assert "Выключены" in last_screen(session).text
    assert optin(app) in actions(last_screen(session))
    await feed(cb_update(A, optin(app)))
    assert "Включены лично вами" in last_screen(session).text
    await feed(msg_update(OWNER, "/admin"))
    await feed(cb_update(OWNER, "adm:g:people"))
    assert OWNER_OPEN in actions(last_screen(session))
    await feed(cb_update(OWNER, OWNER_OPEN))
    assert "Согласились: 1" in last_screen(session).text
    assert "Выключено" in last_screen(session).text
    await feed(cb_update(OWNER, OWNER_SEGMENTS))
    assert "Сегменты аудитории" in last_screen(session).text
    await feed(cb_update(A, USER_OFF))
    assert "отозвано" in last_screen(session).text
    assert not app.retention.opted(A, app.retention.current()[1].scope)


async def test_enable_and_stale_owner_actions(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(cb_update(OWNER, OWNER_OPEN))
    enable = next(a for a in actions(last_screen(session)) if a.startswith("ret:a:set:0:1:"))
    await feed(cb_update(A, enable))
    assert not app.retention.current()[1].enabled
    await feed(cb_update(OWNER, enable))
    p = app.retention.current()[1]
    assert p.enabled
    await feed(cb_update(OWNER, enable))
    assert app.retention.current()[1] == p
    assert session.of(AnswerCallbackQuery)[-1].show_alert


async def test_revoke_even_with_ban_and_subscription_gate(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    await feed(cb_update(A, optin(app)))
    app.set("required_channel", "@chan")
    session.member_status = "left"
    app.db.set_banned(A, True)
    await feed(msg_update(A, "/reminders off"))
    assert "отозвано" in last_screen(session).text
    assert not app.retention.opted(A, app.retention.current()[1].scope)
    await feed(cb_update(A, optin(app)))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    assert not app.retention.opted(A, app.retention.current()[1].scope)


async def test_group_and_other_chat_cannot_change_consent(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    foreign_chats = ({"id": -100123, "type": "group", "title": "g"}, {"id": B, "type": "private"})
    for chat in foreign_chats:
        await feed(cb_update(A, optin(app), chat=chat))
        assert session.of(AnswerCallbackQuery)[-1].show_alert
        assert not app.retention.opted(A, app.retention.current()[1].scope)
    await feed(cb_update(A, optin(app)))
    for chat in foreign_chats:
        await feed(msg_update(A, "/reminders off", chat=chat))
        assert app.retention.opted(A, app.retention.current()[1].scope)
        await feed(cb_update(A, USER_OFF, chat=chat))
        assert session.of(AnswerCallbackQuery)[-1].show_alert
        assert app.retention.opted(A, app.retention.current()[1].scope)


async def test_preferences_do_not_become_withdrawal_details(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    app.set("min_withdraw", 10)
    app.db.add_balance(A, 10000)
    await feed(msg_update(A, "💸 Вывод"))
    await feed(msg_update(A, "30"))
    await feed(msg_update(A, "/reminders off"))
    assert app.db.scalar("SELECT COUNT(*) FROM withdrawals") == 0
    assert app.db.user(A)["balance"] == 10000
    await feed(msg_update(A, "fixture destination"))
    assert app.db.scalar("SELECT COUNT(*) FROM withdrawals") == 1
    assert app.db.user(A)["balance"] == 7000


async def test_owner_transfer_and_live_callback(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    old = optin(app)
    await feed(cb_update(A, old))
    cfg = read_config(tmp_path)
    write_config(tmp_path, {**cfg, "owner_id": B})
    await feed(cb_update(A, old))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    await feed(cb_update(OWNER, OWNER_OPEN))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    await feed(cb_update(B, OWNER_OPEN))
    assert "Согласились: 0" in last_screen(session).text


async def test_delivery_with_optout_and_no_reward(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    now = [int(datetime(2026, 11, 1, 11, tzinfo=TZ).timestamp())]
    app.retention.clock = lambda: now[0]
    await feed(msg_update(A, "/start"))
    await feed(cb_update(A, optin(app)))
    app.retention.set_policy(OWNER, "0", enabled=True, days=7)
    balance = app.db.user(A)["balance"]
    now[0] += 7 * DAY

    async def no_wait(_):
        return None

    session.clear()
    assert await app.retention.batch(lambda uid: send_reminder(bot, uid), pause=no_wait) == 1
    msg = session.of(SendMessage)[-1]
    assert msg.chat_id == A and msg.disable_notification is True
    assert USER_OFF in actions(msg) and "https://" not in msg.text
    assert await app.retention.batch(lambda uid: send_reminder(bot, uid), pause=no_wait) == 0
    assert app.db.user(A)["balance"] == balance


@pytest.mark.parametrize("template", ["microtasks", "digishop"])
async def test_legacy_creator_retention_report_now_supports_remaining_templates(tmp_path, bot, template):
    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(A, "/start"))
    data = read(app.dir / "bot.db", template, exclude_uid=OWNER)
    assert data["status"] == "ok" and data["active"][1] == 1


@pytest.mark.parametrize("text,expected", [
    ("/reminders", USER_OPEN), ("/reminders off", USER_OFF), ("/reminders@KID_bot off", USER_OFF),
    ("/reminders@different_bot", None), ("/remindersx", None), ("обычный текст", None),
])
def test_command_parser(text, expected):
    assert command_action(text, "kid_bot") == expected
