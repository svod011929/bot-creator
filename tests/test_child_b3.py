"""Reachability, scope and form navigation in the compact child UI."""

import json

import pytest
from aiogram.methods import EditMessageText

from child import compact, design, refstars2
from child.core import BTN_ADMIN
from child.inline_nav import menu_callback
from child.workspace import GUIDES
from tests.conftest import cb_update, msg_update
from tests.test_admin_navigation_ui import latest, paths
from tests.test_child_bots import OWNER, A, make


def routes(markup):
    return {b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data}


async def traverse(feed, session, uid, first, prefix):
    found, seen = set(first), set()
    while todo := {r for r in found - seen if r and r.startswith(prefix)}:
        route = min(todo)
        seen.add(route)
        await feed(cb_update(uid, route))
        assert isinstance(latest(session), EditMessageText)
        assert len(latest(session).reply_markup.inline_keyboard) <= 5
        assert compact.HOME in paths(session) or "rs2:refresh" in paths(session)
        found.update(paths(session))
        assert len(seen) <= 8
    return found


@pytest.mark.parametrize("key", GUIDES)
async def test_every_action(tmp_path, bot, session, key):
    app, feed = make(tmp_path, key, bot)
    for uid in (OWNER, A):
        await feed(msg_update(uid, "/start"))
        await feed(msg_update(uid, "/menu"))
        assert len(latest(session).reply_markup.inline_keyboard) <= 4
        found = await traverse(feed, session, uid, paths(session), "sections:")
        assert routes(app.classic_menu(uid)) <= found
        assert (menu_callback(BTN_ADMIN) in found) == (uid == OWNER)
        assert all(len(r.encode()) <= 64 for r in found if r)
        await feed(cb_update(uid, compact.HOME))
        assert "Главная" in latest(session).text
    await feed(msg_update(OWNER, "/admin"))
    assert len(latest(session).reply_markup.inline_keyboard) == 4
    assert "adm:g:template" in paths(session)
    await feed(cb_update(OWNER, "adm:g:template"))
    found = paths(session)
    for group in compact.STAR_GROUPS:
        if "adm:g:" + group in found:
            await feed(cb_update(OWNER, "adm:g:" + group))
            assert "adm:g:template" in paths(session)
            found |= paths(session)
    assert {route for _, route in app.template.ADMIN_BUTTONS} <= found
    await feed(cb_update(OWNER, "adm:set"))
    groups = {r for r in paths(session) if r and r.startswith("adm:cfg:")}
    keys = set()
    for route in sorted(groups):
        await feed(cb_update(OWNER, route))
        assert "adm:set" in paths(session)
        keys.update(r[4:] for r in paths(session) if r and r.startswith("set:"))
    assert keys == {st.key for st in app.info.settings} - {"required_channel", "channel_url"}
    n = len(session.of(EditMessageText))
    for route in ("adm:g:template", "adm:g:service", *groups):
        await feed(cb_update(A, route))
    assert n == len(session.of(EditMessageText))
    app.db.conn.close()


@pytest.mark.parametrize("key", GUIDES)
async def test_custom_layout_untouched(tmp_path, bot, session, key):
    app, feed = make(tmp_path, key, bot)
    await feed(msg_update(A, "/start"))
    doc = design.initial_document(key, app.template.menu_rows(app))
    doc["current"]["order"].reverse()
    doc["current"]["mode"] = "focus"
    file = tmp_path / design.FILE
    raw = json.dumps(doc)
    file.write_text(raw)
    assert app.menu(A) == app.classic_menu(A)
    assert app.menu(A).inline_keyboard[0][0].text == doc["current"]["order"][0]
    assert file.read_text() == raw
    app.db.conn.close()


async def test_refstars_more_and_previous_buttons(tmp_path, bot, session):
    app, feed = make(tmp_path, "starbot", bot)
    await feed(msg_update(A, "/start"))
    app.db._set_meta(refstars2.KEY, "2")
    await feed(msg_update(A, "/menu"))
    assert len(latest(session).reply_markup.inline_keyboard) <= 5
    found = await traverse(feed, session, A, paths(session), "rs2:more")
    assert routes(app.classic_menu(A)) - {compact.HOME} <= found
    assert {"rs:promo", "rs:gifts", "r7:box:mine:0", "rs2:friends"} <= found
    await feed(cb_update(A, "rs2:refresh"))
    assert "rs2:more" in paths(session)
    app.db.conn.close()


async def test_cancel_without_changes_and_legacy_settings(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "adm:set:0"))
    assert "set:click_reward" in paths(session)
    value = app.s["click_reward"]
    await feed(cb_update(OWNER, "set:click_reward"))
    back = "adm:cfg:bonus:0"
    assert back in paths(session)
    await feed(cb_update(OWNER, "sections:0"))
    assert back in paths(session)
    await feed(cb_update(OWNER, back))
    assert "set:click_reward" in paths(session)
    await feed(msg_update(OWNER, "75"))
    assert app.s["click_reward"] == value
    app.db.conn.close()


def test_available_payment_wording():
    from child.workspace import home_text
    assert "Доступны автовыплаты" in home_text("starbot", "Бот", 1200, "⭐", automatic=True)
    assert "вручную" in home_text("starbot", "Бот", 1200, "⭐")
