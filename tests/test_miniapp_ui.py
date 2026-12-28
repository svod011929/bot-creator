"""Telegram entry points through the real Dispatcher and fake Telegram session."""
from __future__ import annotations

import pytest
from aiogram.methods import EditMessageText, SendMessage

from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, env  # noqa: F401
from tests.test_creator_selection import OWNER, selection_fixture  # noqa: F401

URL = "https://mini.example.test/miniapp/"


def latest(session):
    return next(m for m in reversed(session.requests) if isinstance(m, (SendMessage, EditMessageText)))


def web_buttons(session):
    return [b for row in getattr(latest(session).reply_markup, "inline_keyboard", []) for b in row if b.web_app]


def enable(ctx):
    ctx.cfg.miniapp_url = URL
    ctx.cfg.miniapp_port = 8098
    ctx.miniapp_ready = True


@pytest.mark.parametrize("command", ["/menu", "/web", "🏠 Главная"])
async def test_ready_entry_points(selection, command):
    ctx, feed, session, _ = selection
    enable(ctx)
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, command))
    if command != "/web":
        assert "hub:more" in {b.callback_data for row in latest(session).reply_markup.inline_keyboard for b in row}
        await feed(cb_update(OWNER, "hub:more"))
    assert [b.web_app.url for b in web_buttons(session)] == [URL]


async def test_disabled_entry_points(selection):
    ctx, feed, session, _ = selection
    enable(ctx)
    ctx.miniapp_ready = False
    await feed(msg_update(OWNER, "/menu"))
    assert not web_buttons(session)
    await feed(cb_update(OWNER, "hub:more"))
    assert not web_buttons(session)
    await feed(msg_update(OWNER, "/web"))
    assert "пока не подключён" in latest(session).text


@pytest.mark.parametrize("command", ["/menu", "/web"])
async def test_private_entry_only(selection, command):
    ctx, feed, session, _ = selection
    enable(ctx)
    await feed(msg_update(OWNER, command, chat={"id": -100123, "type": "group"}))
    assert not web_buttons(session)
    assert "личный чат" in latest(session).text


async def test_web_does_not_consume_active_form(selection):
    ctx, feed, session, state = selection
    enable(ctx)
    await state.set_state("Admin:price")
    await state.set_data({"keep": "fixture"})
    await feed(msg_update(OWNER, "/web"))
    assert "Завершите текущую настройку" in latest(session).text
    assert await state.get_state() == "Admin:price"
    assert await state.get_data() == {"keep": "fixture"}


async def test_admin_entry_and_legacy_links(env):  # noqa: F811
    ctx, feed, session = env
    enable(ctx)
    await feed(msg_update(ADMIN, "/admin"))
    assert "меню 7Б.2" in latest(session).text
    assert "a:g:clients" in [b.callback_data for row in latest(session).reply_markup.inline_keyboard for b in row]
    await feed(cb_update(ADMIN, "a:g:more"))
    assert [b.web_app.url for b in web_buttons(session)] == [URL + "?section=admin"]
    await feed(cb_update(ADMIN, "a:main"))
    assert not web_buttons(session)
