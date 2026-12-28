from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import SendMessage
from aiogram.types import ReplyKeyboardRemove

from creator.__main__ import register_commands
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, make
from tests.test_economics_ui import ADMIN, economic_env, last, paths  # noqa: F401


@pytest.mark.parametrize("template", ["starbot", "refbot", "clicker", "digishop", "gram"])
async def test_archive_roundtrip(tmp_path, bot, session, template):
    app, feed = make(tmp_path, template, bot)
    try:
        db = app.db
        for i in range(8):
            db.exec("INSERT INTO tasks(title,url,channel,reward) VALUES(?,?,?,?)", f"Test <{i}>", "https://example.org", "", 100)
        db.upsert_user(A, None, "Test", None)
        db.exec("INSERT INTO task_done(user_id,task_id) VALUES(?,1)", A)
        await feed(cb_update(OWNER, "adm:tasks"))
        assert "own:list:1:1" in paths(session)
        await feed(cb_update(OWNER, "own:list:1:1"))
        assert "own:card:1:1:1" in paths(session)
        await feed(cb_update(OWNER, "tdel:1"))
        assert "Выполнений · 1" in last(session).text
        await feed(cb_update(A, "own:apply:1:0:1"))
        assert db.scalar("SELECT active FROM tasks WHERE id=1") == 1
        await feed(cb_update(OWNER, "own:ask:1:1:1"))
        assert "own:apply:1:1:1" in paths(session)
        await feed(cb_update(OWNER, "own:apply:1:1:1"))
        assert not db.scalar("SELECT active FROM tasks WHERE id=1")
        await feed(cb_update(OWNER, "own:ask:0:0:1"))
        await feed(cb_update(OWNER, "own:apply:0:0:1"))
        assert db.scalar("SELECT active FROM tasks WHERE id=1") == 1
        assert db.complete_task(A, 1, expected=("https://example.org", "", 100)) is None
    finally:
        app.db.conn.close()


async def test_menu_survives_restart(tmp_path, bot, session):
    for _ in range(2):
        app, feed = make(tmp_path, "clicker", bot)
        app.db.upsert_user(A, None, "Existing", None)
        await feed(msg_update(A, "/start"))
        app.db.conn.close()
        bot._inline_menu_migrated.clear()
    assert sum(isinstance(m.reply_markup, ReplyKeyboardRemove) for m in session.of(SendMessage)) == 1


async def test_jump_search(economic_env):  # noqa: F811
    ctx, feed, session, _ = economic_env
    await feed(cb_update(ADMIN, "ux:b"))
    assert "ux:jump" in paths(session)
    await feed(cb_update(ADMIN, "ux:jump"))
    await feed(msg_update(ADMIN, "3"))
    assert "ux:p:1" in paths(session)
    await feed(cb_update(ADMIN, "ux:search"))
    await feed(msg_update(ADMIN, "ЗаДаНия"))
    assert "Задания" in str(last(session).reply_markup)


async def test_start_commands_temporary_failure():
    bot = SimpleNamespace(set_my_commands=AsyncMock(side_effect=TimeoutError))
    await register_commands(bot, [])
    bot.set_my_commands.assert_awaited_once()


async def test_new_start_and_tasks(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    try:
        await feed(msg_update(A, "/start r" + ("9" * 40)))
        assert app.db.user(A)["referrer_id"] is None
        assert not any(isinstance(m.reply_markup, ReplyKeyboardRemove) for m in session.of(SendMessage))
        for i in range(7):
            app.db.exec("INSERT INTO tasks(title,url,channel,reward) VALUES(?,?,?,?)", str(i), "https://example.org", "", 100)
        await feed(cb_update(A, "tc:page:1"))
        assert "task:2:1" in paths(session)
        await feed(cb_update(A, "task:2:bad"))
        assert app.db.user(A)["balance"] == 0
        await feed(cb_update(A, "task:2:1"))
        assert "task:1:1" in paths(session)
        await feed(cb_update(A, "task:1:1"))
        assert "task:7" in paths(session) and app.db.user(A)["balance"] == 200
    finally:
        app.db.conn.close()
