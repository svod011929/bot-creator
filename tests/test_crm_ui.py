"""Dispatcher-level CRM and personal order admission regression scenarios."""
import re

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import crm
from creator.staff_access import ALL, save_grant
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, BUYER, OWNER, TOKEN, env  # noqa: F401
from tests.test_lavepay import lenv  # noqa: F401

OTHER_ADMIN = 778
STAFF = 810


def latest(session):
    return next(m for m in reversed(session.requests) if isinstance(m, (EditMessageText, SendMessage)))


def paths(session):
    return [b.callback_data for row in latest(session).reply_markup.inline_keyboard for b in row if b.callback_data]


def path(session, pattern):
    return next(value for value in paths(session) if re.fullmatch(pattern, value))


def confirm_button(session):
    return path(session, r"crm:confirm:[A-Za-z0-9_-]+")


def change(ctx, action, value, uid=OWNER):
    return crm.change(ctx.db, ctx.cfg, ADMIN, uid, action, value, crm.profile(ctx.db, uid).revision)


def seed(ctx, uid=OWNER, template="clicker", title="Мой Бот", **fields):
    ctx.db.upsert_user(uid, f"owner{uid}", "Fixture")
    did = ctx.db.create_draft(uid, template, TOKEN, "fixture_bot", title)
    bid = ctx.db.materialize_draft(did, 1000)
    ctx.db.update_bot(bid, **fields)
    return bid


async def test_crm_navigation_profile_history_and_note(env):  # noqa: F811
    ctx, feed, session = env
    bid = seed(ctx)
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:g:people"))
    assert "crm:home" in paths(session)
    await feed(cb_update(ADMIN, "crm:home"))
    await feed(cb_update(ADMIN, "crm:open:clients"))
    assert f"crm:client:{OWNER}" in paths(session)
    await feed(cb_update(ADMIN, f"crm:client:{OWNER}"))
    assert "Карточка клиента" in latest(session).text and "Ботов: 1" in latest(session).text
    assert f"crm:owner:{OWNER}" in paths(session)
    await feed(cb_update(ADMIN, f"crm:edit:{OWNER}:stage:priority"))
    assert crm.profile(ctx.db, OWNER).stage == "normal"
    await feed(cb_update(ADMIN, confirm_button(session)))
    assert crm.profile(ctx.db, OWNER).stage == "priority"
    await feed(cb_update(ADMIN, f"crm:note:{OWNER}"))
    await feed(cb_update(ADMIN, f"crm:edit:{OWNER}:note:contact"))
    confirmation = confirm_button(session)
    await feed(cb_update(ADMIN, confirmation))
    await feed(cb_update(ADMIN, confirmation))
    assert crm.profile(ctx.db, OWNER).revision == 2
    await feed(cb_update(ADMIN, f"crm:hist:{OWNER}:0"))
    assert "Связались с клиентом" in latest(session).text and "Приоритет" in latest(session).text
    await feed(cb_update(ADMIN, f"crm:owner:{OWNER}"))
    assert f"a:bot:{bid}" in paths(session)
    await feed(cb_update(ADMIN, "a:alog:0:crm"))
    assert "всего 2" in latest(session).text


async def test_old_confirm_cancel_and_concurrent_revision(env):  # noqa: F811
    ctx, feed, session = env
    seed(ctx)
    await feed(cb_update(ADMIN, f"crm:edit:{OWNER}:orders:1"))
    old = confirm_button(session)
    await feed(cb_update(ADMIN, f"crm:client:{OWNER}"))
    await feed(cb_update(ADMIN, old))
    assert crm.orders_allowed(ctx.db, OWNER)
    await feed(cb_update(ADMIN, f"crm:edit:{OWNER}:orders:1"))
    old = confirm_button(session)
    ctx.cfg.admin_ids.add(OTHER_ADMIN)
    await feed(cb_update(OTHER_ADMIN, f"crm:edit:{OWNER}:stage:followup"))
    await feed(cb_update(OTHER_ADMIN, confirm_button(session)))
    await feed(cb_update(ADMIN, old))
    assert crm.orders_allowed(ctx.db, OWNER) and crm.profile(ctx.db, OWNER).stage == "followup"


async def test_root_only_routes_and_group_refusal(env):  # noqa: F811
    ctx, feed, session = env
    seed(ctx)
    ctx.db.upsert_user(STAFF, None, "Fixture")
    save_grant(ctx.db, ctx.cfg, ADMIN, STAFF, ALL, 0, None)
    await feed(cb_update(ADMIN, f"crm:edit:{OWNER}:orders:1"))
    confirmation = confirm_button(session)
    for uid in (OWNER, STAFF):
        for callback in ("crm:home", f"crm:client:{OWNER}", f"crm:edit:{OWNER}:orders:1", confirmation):
            await feed(cb_update(uid, callback))
            assert session.of(AnswerCallbackQuery)[-1].text == "Нет доступа"
    data = cb_update(ADMIN, confirmation).model_dump(by_alias=True, exclude_none=True)
    data["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    await feed(Update.model_validate(data))
    assert crm.orders_allowed(ctx.db, OWNER)
    ctx.cfg.admin_ids.remove(ADMIN)
    await feed(cb_update(ADMIN, confirmation))
    assert crm.orders_allowed(ctx.db, OWNER)


async def test_catalog_combines_filters_search_and_pagination(env):  # noqa: F811
    ctx, feed, session = env
    ids = [seed(ctx, status="running", vip=1) for _ in range(10)]
    wrong = seed(ctx, status="error", vip=1)
    seed(ctx, uid=BUYER, status="running", vip=1)
    await feed(cb_update(ADMIN, f"crm:owner:{OWNER}"))
    await feed(cb_update(ADMIN, path(session, r"crm:fields:[0-9a-f]{12}:status")))
    await feed(cb_update(ADMIN, path(session, r"crm:filter:[0-9a-f]{12}:status:running")))
    await feed(cb_update(ADMIN, path(session, r"crm:fields:[0-9a-f]{12}:flag")))
    await feed(cb_update(ADMIN, path(session, r"crm:filter:[0-9a-f]{12}:flag:vip")))
    await feed(cb_update(ADMIN, path(session, r"crm:search:[0-9a-f]{12}")))
    await feed(msg_update(ADMIN, "МОЙ БОТ"))
    assert "Всего: 10" in latest(session).text
    assert f"a:bot:{wrong}" not in paths(session)
    assert f"a:bot:{ids[-1]}" in paths(session)
    await feed(cb_update(ADMIN, path(session, r"crm:list:[0-9a-f]{12}:1")))
    assert "стр. 2/2" in latest(session).text and f"a:bot:{ids[0]}" in paths(session)
    assert f"a:bot:{ids[-1]}" not in paths(session)
    await feed(cb_update(ADMIN, path(session, r"crm:reset:[0-9a-f]{12}")))
    assert "Всего: 11" in latest(session).text and f"Владелец: <code>{OWNER}</code>" in latest(session).text


async def test_catalog_rejects_stale_filter_token_and_secret_search(env):  # noqa: F811
    ctx, feed, session = env
    seed(ctx)
    await feed(cb_update(ADMIN, "crm:open:clients"))
    old = path(session, r"crm:fields:[0-9a-f]{12}:stage")
    await feed(cb_update(ADMIN, "crm:open:bots"))
    await feed(cb_update(ADMIN, old))
    assert "устарел" in session.of(AnswerCallbackQuery)[-1].text
    await feed(cb_update(ADMIN, path(session, r"crm:search:[0-9a-f]{12}")))
    await feed(msg_update(ADMIN, TOKEN))
    assert TOKEN not in latest(session).text and "без токенов" in latest(session).text


async def test_new_crm_screens_escape_names_and_bound_callbacks(env):  # noqa: F811
    ctx, feed, session = env
    seed(ctx)
    ctx.db.upsert_user(OWNER, "not valid", "<b>Client & data</b>")
    await feed(cb_update(ADMIN, f"crm:client:{OWNER}"))
    assert "&lt;b&gt;Client &amp; data&lt;/b&gt;" in latest(session).text
    assert TOKEN not in latest(session).text
    for callback in ("crm:home", "crm:open:clients", "crm:open:bots", f"crm:stage:{OWNER}", f"crm:note:{OWNER}"):
        await feed(cb_update(ADMIN, callback))
        assert len(latest(session).text.encode("utf-16-le")) // 2 < 4096
        assert all(len(value.encode()) <= 64 for value in paths(session))
        assert TOKEN not in latest(session).text


async def test_personal_pause_blocks_stale_create_and_balance_only_for_client(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "tpl:clicker"))
    change(ctx, "orders", "1")
    await feed(msg_update(OWNER, TOKEN))
    assert ctx.db.scalar("SELECT COUNT(*) FROM drafts") == 0
    await feed(msg_update(OWNER, "🔨 Создать бота"))
    assert paths(session) == ["create", "home:main"]
    await feed(cb_update(OWNER, "tpl:clicker"))
    assert "недоступен" in session.of(AnswerCallbackQuery)[-1].text
    await feed(msg_update(BUYER, "🔨 Создать бота"))
    assert "tpl:clicker" in paths(session)
    did = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
    ctx.db.change_balance(OWNER, 100000, "topup", "fixture")
    assert ctx.expected_amount(OWNER, f"create:{did}")[0] is None
    await feed(cb_update(OWNER, f"bal:create:{did}"))
    assert ctx.db.user(OWNER)["balance"] == 100000 and not ctx.db.draft(did)["used"]
    change(ctx, "orders", "0")
    assert ctx.expected_amount(OWNER, f"create:{did}")[0] == ctx.template_price("clicker")


async def test_personal_pause_keeps_issued_invoice_and_topup(lenv):  # noqa: F811
    ctx, _, _, fake, _ = lenv
    did = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
    row = await ctx.lave.create(OWNER, f"create:{did}", "Fixture order")
    change(ctx, "orders", "1")
    calls = len(fake.calls)
    with pytest.raises(ValueError):
        await ctx.lave.create(OWNER, f"create:{did}", "Fixture order")
    assert len(fake.calls) == calls
    assert ctx.expected_amount(OWNER, "topup:10000")[0] == 10000
    fake.pay(row["invoice_id"])
    await ctx.lave.check(row["id"])
    assert ctx.db.draft(did)["used"] == 1 and len(ctx.db.user_bots(OWNER)) == 1
    await ctx.lave.check(row["id"])
    assert len(ctx.db.user_bots(OWNER)) == 1


async def test_legacy_user_finance_history_no_longer_stops_at_fifty(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.upsert_user(OWNER, None, "Fixture")
    for i in range(65):
        ctx.db.change_balance(OWNER, 1, "topup", f"fixture-{i}")
    await feed(cb_update(ADMIN, f"a:uhist:{OWNER}:8"))
    assert "стр. 9/9" in latest(session).text and "fixture-0" in latest(session).text
