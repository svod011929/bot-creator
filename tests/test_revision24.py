import pytest
from aiogram.methods import AnswerCallbackQuery

from child import ads, checks
from creator.handlers.admin import _cleanup_candidates
from creator.tgrass import child_has_reserves
from tests.conftest import cb_update, msg_update
from tests.test_admin_navigation_ui import paths
from tests.test_admin_panel import _alive, seed_bots
from tests.test_ads18 import app as ads_fixture
from tests.test_child_bots import A, make
from tests.test_creator_flow import ADMIN, OWNER
from tests.test_creator_flow import env as creator_env
from tests.test_exchange19 import draft
from tests.test_monetization_ui import bot as new_bot

env = creator_env
app = ads_fixture


@pytest.mark.parametrize("route,prefix", [("a:cleanup:ask", "a:cleanup:yes:"), ("a:mass:del_error_ask", "a:mass:del_error_yes:")])
async def test_batch(env, route, prefix):
    ctx, feed, session = env
    first = seed_bots(ctx, 1, status="error")[0]
    await feed(cb_update(ADMIN, route))
    old = next(i for i in paths(session) if i.startswith(prefix))
    ctx.db.update_bot(first, status="running")
    second = seed_bots(ctx, 1, status="error")[-1]
    await feed(cb_update(ADMIN, old))
    assert _alive(ctx) == {first, second}
    new = next(i for i in paths(session) if i.startswith(prefix))
    assert old != new
    await feed(cb_update(ADMIN, new))
    assert _alive(ctx) == {first}


def test_reserved(app):
    db = app.db
    assert not child_has_reserves(app.dir)
    cid = ads.create(db, A, draft(qty=1, fee=100))
    assert child_has_reserves(app.dir)
    ads.change(app, A, cid, "close")
    assert not child_has_reserves(app.dir)
    db._set_meta("gifts:enabled", "1")
    g = checks.issue(db, A, 100, 100, None, "a" * 24)
    assert db.user(A)["balance"] == 0 and child_has_reserves(app.dir)
    checks.cancel(db, A, g["id"])
    assert not child_has_reserves(app.dir)


async def test_cleanup_reserve(env):
    import sqlite3

    ctx, _, _ = env
    bid = seed_bots(ctx, 1, status="stopped")[0]
    folder = ctx.sup.bot_dir(bid)
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "bot.db")
    db.executescript(
        "create table users(balance);create table gift_checks(remaining,cancelled);insert into gift_checks values(1,NULL);"
    )
    assert not _cleanup_candidates(ctx)
    db.execute("update gift_checks set remaining=0")
    db.commit()
    assert _cleanup_candidates(ctx)
    db.close()


@pytest.mark.parametrize(
    "template,prefix,route", [("clicker", "events", "cnt:"), ("refbot", "teams", "cnt:"), ("starbot", "pres", "brand:")]
)
async def test_direct_links(env, template, prefix, route):
    ctx, feed, session = env
    bid = new_bot(ctx, template)
    await feed(msg_update(OWNER, f"/start {prefix}_{bid}"))
    assert any(i.startswith(route) for i in paths(session))
    await feed(msg_update(OWNER, f"/start {prefix}_" + "9" * 40))
    assert "устарела" in session.texts()[-1]


async def test_forms(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    await feed(msg_update(A, "/start"))
    app.db._set_meta("gifts:enabled", "1")
    app.db.add_balance(A, 500)
    await feed(cb_update(A, "gc:many"))
    await feed(cb_update(A, "ad:home"))
    assert "cancel" in session.of(AnswerCallbackQuery)[-1].text
    await feed(msg_update(A, "1 2"))
    assert any(i.startswith("gc:issue:") for i in paths(session))
    app.db.conn.close()


async def test_archived(tmp_path, bot, session):
    app, feed = make(tmp_path, "starbot", bot)
    await feed(msg_update(A, "/start"))
    for data in ("sky:home", "trk:mine:0"):
        await feed(cb_update(A, data))
        assert "/menu" in session.of(AnswerCallbackQuery)[-1].text
    assert app.sky is None and app.tracks is None
    app.db.conn.close()


async def test_commands_not_payment_details(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    app.set("min_withdraw", 1)
    await feed(msg_update(A, "/start"))
    app.db.add_balance(A, 1000)
    await feed(msg_update(A, "/withdraw"))
    await feed(msg_update(A, "5"))
    for text in ("/ads", "/checks", "/earn", " ", "a" * 301):
        await feed(msg_update(A, text))
        assert app.db.user(A)["balance"] == 1000
        assert not app.db.scalar("SELECT count(*) FROM withdrawals")
    await feed(msg_update(A, "recipient"))
    assert app.db.user(A)["balance"] == 500
    assert app.db.scalar("SELECT details FROM withdrawals") == "recipient"
    app.db.conn.close()


async def test_retired_controls_are_read_only(env):
    ctx, feed, session = env
    bid = new_bot(ctx, "clicker")
    for route in ("cab:promo", f"b:{bid}:blapply", f"b:{bid}:bl"):
        await feed(cb_update(OWNER, route))
        assert "отключен" in session.of(AnswerCallbackQuery)[-1].text
    assert not ctx.db.scalar("SELECT count(*) FROM ad_campaigns")


async def test_old_microtasks_buttons(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    await feed(msg_update(A, "/start"))
    initial = app.db.user(A)["balance"]
    for route in ("mt:mgram:1", "mt:mgramcheck:1"):
        await feed(cb_update(A, route))
        assert "отключены" in session.of(AnswerCallbackQuery)[-1].text
    assert app.db.user(A)["balance"] == initial
    app.db.conn.close()
