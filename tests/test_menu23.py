import pytest

from child import checks
from child.workspace import GUIDES
from creator import op22
from tests.conftest import cb_update, msg_update
from tests.test_admin_navigation_ui import latest, paths
from tests.test_child_bots import OWNER, A, make
from tests.test_creator_flow import ADMIN, BUYER
from tests.test_creator_flow import env as previous
from tests.test_op22 import launch_op

env = previous


async def test_admin_op_total(env):
    ctx, feed, session = env
    x, bid, cid, bot = await launch_op(env)
    await op22.gate(x.db, bid, BUYER, bot)
    bot.status = "member"
    await op22.gate(x.db, bid, BUYER, bot)
    for route, targets in [
        ("a:g:integ", {"ad:settings", "net:admin"}),
        ("ad:settings", {"ad:mod:0", "ad:cases:0", "net:admin"}),
        ("net:admin", {"a:g:integ", "ad:all:0"}),
        ("a:monetization:7", {"net:admin", "ad:settings"}),
        ("net:home", {"net:op", "ad:help", "mon:home:30"}),
        ("mon:home:30", {"net:home"}),
    ]:
        await feed(cb_update(ADMIN, route))
        assert targets <= paths(session), route
        if route == "net:admin":
            assert "Оборот · 10 ₽" in latest(session).text and "Исполнители · 0 ₽" in latest(session).text


@pytest.mark.parametrize("key", GUIDES)
async def test_money_navigation(tmp_path, bot, session, key):
    app, feed = make(tmp_path, key, bot)
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "adm:g:money"))
    routes = paths(session)
    assert ("gc:home" in routes) == (key in checks.SUPPORTED)
    assert ("ad:settings" in routes) == (key == "microtasks")
    if key in checks.SUPPORTED:
        await feed(cb_update(OWNER, "gc:home"))
        assert {"gc:sent:0", "adm:g:money"} <= paths(session)
        await feed(msg_update(A, "/start"))
        assert "adm:g:money" not in paths(session)
    if key == "microtasks":
        await feed(cb_update(OWNER, "ad:settings"))
        assert "ad:home" in paths(session)


@pytest.mark.parametrize("key", GUIDES)
async def test_visible_destinations(tmp_path, bot, session, key):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from child.core import install_bot_commands

    app, feed = make(tmp_path, key, bot)
    recorder = SimpleNamespace(set_my_commands=AsyncMock())
    await install_bot_commands(recorder, app)
    commands = {item.command for item in recorder.set_my_commands.await_args_list[0].args[0]}
    assert ("checks" in commands) == (key in checks.SUPPORTED)
    assert ("ads" in commands) == (key == "microtasks")
    assert ("withdraw" in commands) == (key != "gram")
    for uid in (A, OWNER):
        await feed(msg_update(uid, "/start"))
        for screen in ["/menu", "/admin"] if uid == OWNER else ["/menu"]:
            await feed(msg_update(uid, screen))
            for route in sorted(x for x in paths(session) if x):
                assert len(route.encode()) <= 64
                await feed(msg_update(uid, screen))
                session.clear()
                await feed(cb_update(uid, route))
                assert session.requests, (key, screen, route)
    app.db.conn.close()


async def test_checks_when_paused(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    app.db._set_meta("gifts:enabled", "1")
    app.db.add_balance(A, 500)
    checks.issue(app.db, A, 100, 2, None, "x" * 24)
    app.db._set_meta("gifts:enabled", "0")
    await feed(msg_update(A, "/menu"))
    assert "sections:0" in paths(session)
    await feed(cb_update(A, "sections:0"))
    assert "gc:home" in paths(session)
    await feed(cb_update(A, "gc:home"))
    assert "gc:sent:0" in paths(session) and "gc:many" not in paths(session)
    app.db.conn.close()
