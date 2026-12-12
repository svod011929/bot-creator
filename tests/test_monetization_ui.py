"""Telegram Dispatcher scenarios using the project's fake Telegram session."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import monetization
from creator.db import now
from creator.handlers import monetization as routes
from creator.platform_config import change
from tests.conftest import cb_update, msg_update
from tests.test_creator_selection import OWNER

pytest_plugins = ("tests.test_creator_selection",)

OTHER = 200
ADMIN = 777
TOKEN = "123456789:AAEexampleexampleexampleexample12345"


def bot(ctx, template="clicker", uid=OWNER, username="fixture_bot"):
    ctx.db.upsert_user(uid, None, "Fixture")
    draft = ctx.db.create_draft(uid, template, TOKEN, username, "Fixture")
    return ctx.db.materialize_draft(draft, 100)


def last(session):
    return [r for r in session.requests if isinstance(r, (EditMessageText, SendMessage))][-1]


def paths(session):
    return [b.callback_data for row in last(session).reply_markup.inline_keyboard for b in row if b.callback_data]


def group(uid, data):
    raw = cb_update(uid, data).model_dump(exclude_none=True)
    raw["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "Fixture"}
    return Update.model_validate(raw)


async def test_cabinet_entry_periods_and_history(selection):
    ctx, feed, session, state = selection
    bid = bot(ctx)
    ctx.db.tgrass_credit(bid, 1, 1, 300, ts=now())
    ctx.db.pf_credit(bid, 2, "fake", 700, ts=now() - 10 * 86400)
    ctx.db.change_balance(OWNER, 2000, "topup")
    await feed(msg_update(OWNER, "💼 Мой кабинет"))
    assert "mon:home:30" in paths(session)
    before = ctx.db.conn.total_changes
    for period, total in (("7", "3 ₽"), ("30", "10 ₽"), ("all", "10 ₽")):
        await feed(cb_update(OWNER, f"mon:home:{period}"))
        assert f"Нетто начислений: {total}" in last(session).text
        assert "Баланс: 30 ₽ · доступно к выводу: 10 ₽" in last(session).text
        assert f"mon:list:{period}:0" in paths(session)
        assert "cab:main" in paths(session) and "cab:history" in paths(session)
    assert ctx.db.conn.total_changes == before
    assert await state.get_state() is None


@pytest.mark.parametrize("template", ["clicker", "refbot", "starbot", "microtasks", "digishop"])
async def test_legacy_earn_entry_opens_new_bot_view_for_every_template(selection, template):
    ctx, feed, session, _ = selection
    bid = bot(ctx, template)
    await feed(cb_update(OWNER, f"b:{bid}:g:earn"))
    assert "Заработок · 30 дней" in last(session).text
    assert "нет записи о заявке" in last(session).text
    assert {f"mon:terms:{bid}:30", f"b:{bid}:bl", f"b:{bid}:mgram", f"b:{bid}:open"} <= set(paths(session))
    assert (f"olp:{bid}" in paths(session)) == (template != "starbot")
    await feed(cb_update(OWNER, f"mon:terms:{bid}:30"))
    assert "Условия подключения" in last(session).text
    assert {f"b:{bid}:tgr", f"b:{bid}:pf", f"b:{bid}:bl", f"b:{bid}:mgram"} <= set(paths(session))
    assert all(len(p.encode()) <= 64 for p in paths(session))
    assert len(last(session).text.encode("utf-16-le")) // 2 < 4096


async def test_personal_history_survives_transfer_and_new_owner_cannot_see_previous_income(selection):
    ctx, feed, session, _ = selection
    bid = bot(ctx)
    ctx.db.upsert_user(OTHER, None, "New owner")
    ctx.db.tgrass_credit(bid, 1, 1, 12345, ts=now())
    ctx.db.tgrass_apply(bid, OWNER, 1)
    ctx.db.tgrass_set(bid, status="approved")
    ctx.tgrass = SimpleNamespace()
    ctx.db.transfer_bot(bid, OTHER)
    await feed(cb_update(OWNER, "mon:home:all"))
    assert "123,45 ₽" in last(session).text and "Ботов в управлении: 0" in last(session).text
    session.clear()
    await feed(cb_update(OWNER, f"mon:bot:{bid}:all"))
    assert not session.of(EditMessageText)
    await feed(cb_update(OTHER, f"mon:bot:{bid}:all"))
    assert "Нетто начислений: 0 ₽" in last(session).text and "123,45 ₽" not in last(session).text
    await feed(cb_update(OTHER, f"b:{bid}:tgr"))
    assert "Начислено в конструкторе: 0 ₽" in last(session).text and "123,45 ₽" not in last(session).text


async def test_list_pagination_and_period_preserved(selection):
    ctx, feed, session, _ = selection
    ids = [bot(ctx, username=f"fixture_{i}") for i in range(10)]
    foreign = bot(ctx, uid=OTHER)
    await feed(cb_update(OWNER, "mon:list:7:0"))
    assert "страница 1/2" in last(session).text
    assert "mon:list:7:1" in paths(session)
    assert f"mon:bot:{ids[-1]}:7" in paths(session)
    assert f"mon:bot:{foreign}:7" not in paths(session)
    await feed(cb_update(OWNER, "mon:list:7:1"))
    assert "страница 2/2" in last(session).text
    assert f"mon:bot:{ids[0]}:7" in paths(session)
    await feed(cb_update(OWNER, f"mon:bot:{ids[0]}:7"))
    assert "Заработок · 7 дней" in last(session).text


async def test_terms_use_current_policy_prices_and_child_activity(selection):
    ctx, feed, session, _ = selection
    bid = bot(ctx, "microtasks")
    ctx.tgrass = ctx.piarflow = SimpleNamespace()
    ctx.db.kv_set("price:TGRASS_REWARD", "123")
    ctx.db.kv_set("price:TGRASS_MIN_USERS", "2")
    change(ctx.db, ctx.cfg, ADMIN, "tgrass.microtasks", 0, 0)
    path = ctx.sup.bot_dir(bid) / "bot.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO users VALUES(1)")
        conn.execute("CREATE TABLE micro_mgram_done(created_at INTEGER)")
        conn.execute("INSERT INTO micro_mgram_done VALUES(?)", (now(),))
        conn.commit()
    before = path.read_bytes(), ctx.db.conn.total_changes
    await feed(cb_update(OWNER, f"mon:terms:{bid}:7"))
    text = last(session).text
    for expected in ("1,23 ₽", "минимум 2", "новые заявки приостановлены", "MGRAM / задания",
                     "выполнено по базе бота (7 дней): 1", "Пользователей в базе: 1"):
        assert expected in text
    assert before == (path.read_bytes(), ctx.db.conn.total_changes)


@pytest.mark.parametrize("path", ["mon:home:7", "mon:list:30:0", "mon:bot:{bid}:30", "mon:terms:{bid}:30", "b:{bid}:g:earn",
                                  "b:{bid}:mgram", "b:{bid}:mgram_reg", "b:{bid}:blapply", "b:{bid}:tgapply",
                                  "b:{bid}:pfapply", "b:{bid}:wh"])
async def test_no_personal_monetization_actions_from_groups(selection, path):
    ctx, feed, session, _ = selection
    bid = bot(ctx)
    before = ctx.db.conn.total_changes
    await feed(group(OWNER, path.format(bid=bid)))
    assert not session.of(EditMessageText) and not session.of(SendMessage)
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    assert ctx.db.conn.total_changes == before


@pytest.mark.parametrize("path", ["mon:home:bad", "mon:list:30:-1", "mon:bot:0:30", "mon:bot:9223372036854775808:30",
                                  "mon:terms:abc:7", "b:abc:g:earn", "mon:bot:999999:30"])
async def test_invalid_callbacks_are_controlled(selection, path):
    ctx, feed, session, _ = selection
    bot(ctx)
    await feed(cb_update(OWNER, path))
    assert not session.of(EditMessageText)
    assert session.of(AnswerCallbackQuery)[-1].show_alert


async def test_active_state_not_cleared(selection):
    ctx, feed, session, state = selection
    bid = bot(ctx)
    await state.set_state("Admin:price")
    await state.set_data({"keep": "fixture"})
    for path in ("mon:home:30", f"b:{bid}:g:earn", f"mon:terms:{bid}:7"):
        await feed(cb_update(OWNER, path))
        assert session.of(AnswerCallbackQuery)[-1].text == routes.ACTIVE
    assert not session.of(EditMessageText)
    assert await state.get_state() == "Admin:price"
    assert await state.get_data() == {"keep": "fixture"}


async def test_transfer_during_render_is_denied(selection, monkeypatch):
    ctx, feed, session, _ = selection
    bid = bot(ctx)
    ctx.db.upsert_user(OTHER, None, "Fixture")
    original = routes._bot_view

    def racing(*args, **kwargs):
        result = original(*args, **kwargs)
        ctx.db.transfer_bot(bid, OTHER)
        return result

    monkeypatch.setattr(routes, "_bot_view", racing)
    await feed(cb_update(OWNER, f"mon:bot:{bid}:30"))
    assert not session.of(EditMessageText)
    assert session.of(AnswerCallbackQuery)[-1].text == routes.DENIED


async def test_db_failure_is_not_false_zero_or_raw_error(selection, monkeypatch):
    ctx, feed, session, _ = selection
    bot(ctx)

    def broken(*args, **kwargs):
        raise sqlite3.DatabaseError("DO NOT DISPLAY SECRET")

    monkeypatch.setattr(monetization, "report", broken)
    await feed(cb_update(OWNER, "mon:home:30"))
    assert not session.of(EditMessageText)
    assert session.of(AnswerCallbackQuery)[-1].text == monetization.UNAVAILABLE


async def test_admin_conditions_reachable_and_private(selection):
    ctx, feed, session, _ = selection
    ctx.db.upsert_user(ADMIN, None, "Admin")
    ctx.db.upsert_user(OWNER, None, "Owner")
    await feed(cb_update(ADMIN, "a:g:integ"))
    assert "a:mon:terms" in paths(session)
    await feed(cb_update(ADMIN, "a:mon:terms"))
    assert "Условия сетей" in last(session).text
    assert {"a:prices", "cf:scope:all", "ik:home", "a:diag:providers", "a:g:integ", "a:main"} <= set(paths(session))
    session.clear()
    await feed(cb_update(OWNER, "a:mon:terms"))
    await feed(group(ADMIN, "a:mon:terms"))
    assert not session.of(EditMessageText)


@pytest.mark.parametrize("action", ["tgr", "pf", "bl", "mgram"])
async def test_existing_network_screens_return_to_new_earn_menu(selection, action):
    ctx, feed, session, _ = selection
    bid = bot(ctx)
    await feed(cb_update(OWNER, f"b:{bid}:{action}"))
    assert f"b:{bid}:g:earn" in paths(session)
