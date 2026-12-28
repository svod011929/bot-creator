"""7B.1. Exercise actual owner routes through Dispatcher without contacting Telegram."""

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from child import templates
from creator.owner_catalog import INDEX, action, favorites, matches, pins
from creator.owner_nav import canonical
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import env as base

env = base
UID = 100


def paths(session):
    kb = next(q.reply_markup for q in reversed(session.requests) if isinstance(q, (SendMessage, EditMessageText)))
    items = [b.callback_data for row in kb.inline_keyboard for b in row if b.callback_data]
    assert all(len(item.encode()) <= 64 for item in items)
    return items


def make(ctx, key, idx):
    db = ctx.db
    db.upsert_user(UID, "test", "User")
    bid = db.materialize_draft(db.create_draft(UID, key, f"10{idx}:TEST", f"test{idx}_bot", "Bot"), 10)
    ctx.sup.write_files(bid)
    return bid


async def test_personal_home(env):
    ctx, feed, session = env
    for cmd in ("/start", "/menu"):
        await feed(msg_update(UID, cmd))
        assert paths(session) == ["home:create", "home:market", "home:cabinet", "info:help", "hub:more", "home:github"]
    for key in ("ref", "jobs", "docs", "income", "history"):
        await feed(cb_update(UID, f"hub:add:{key}:0"))
    assert favorites(ctx.db, UID) == ["ref", "jobs", "docs", "income"]
    await feed(cb_update(UID, "home:main"))
    assert {"home:partners", "ad:jobs:0", "info:docs", "mon:home:30"} <= set(paths(session))
    assert paths(session).count("home:github") == 1
    await feed(cb_update(UID, "hub:drop:ref"))
    assert "ref" not in favorites(ctx.db, UID)
    assert not favorites(ctx.db, 777)
    await feed(msg_update(777, "/start"))
    assert "a:main" in paths(session) and "mon:home:30" not in paths(session)
    assert paths(session).count("home:github") == 1
    await feed(cb_update(UID, "hub:add:admin:0"))
    assert "admin" not in favorites(ctx.db, UID)


async def test_card_paths(env):
    ctx, feed, session = env
    for i, template in enumerate(templates.TEMPLATE_MODULES):
        bid = make(ctx, template, i)
        base = f"b:{bid}:"
        await feed(cb_update(UID, base + "open"))
        assert {base + x for x in ("set", "g:manage", "g:hosting", "g:earn")} <= set(paths(session))
        assert not {base + x for x in ("transfer", "del", "sell", "unsell")} & set(paths(session))
        await feed(cb_update(UID, base + "set"))
        assert base + "g:content" in paths(session)
        assert f"setup:{bid}:{template}:channel" in paths(session)
        assert (f"c29:{bid}:home" in paths(session)) == (template == "starbot")
        await feed(cb_update(UID, base + "g:content"))
        assert f"dsg:{bid}:open" in paths(session)
        await feed(cb_update(UID, base + "g:earn"))
        assert f"mon:bot:{bid}:30" in paths(session)
        assert (f"olp:{bid}" in paths(session)) == (template != "starbot")
        await feed(cb_update(UID, base + "g:manage"))
        assert f"hub:rights:{bid}" in paths(session)
        await feed(cb_update(UID, f"hub:rights:{bid}"))
        assert {base + x for x in ("del", "transfer", "sell")} <= set(paths(session))
        await feed(cb_update(UID + 1, f"hub:rights:{bid}"))
        assert session.of(AnswerCallbackQuery)[-1].show_alert
        assert ctx.db.bot(bid)["owner_id"] == UID


async def test_finder_and_pins(env):
    ctx, feed, session = env
    make(ctx, "clicker", 1)
    bid = make(ctx, "starbot", 2)
    await feed(msg_update(UID, "/search"))
    await feed(msg_update(UID, "подарки"))
    assert "hub:pick:auto:0" in paths(session)
    await feed(cb_update(UID, "hub:pick:auto:0"))
    assert [r for r in paths(session) if r.startswith("c29:")] == [f"c29:{bid}:home"]
    await feed(msg_update(UID, "/search продлить хостинг"))
    assert "hub:pick:host:0" in paths(session)
    await feed(cb_update(UID, f"hub:pin:{bid}"))
    assert f"hub:unpin:{bid}" in paths(session)
    await feed(cb_update(UID + 1, f"hub:pin:{bid}"))
    assert not pins(ctx.db, UID + 1)
    await feed(msg_update(UID, "/bots"))
    assert paths(session)[0] == f"b:{bid}:open"
    flt = next(r for r in paths(session) if r.endswith(":filter"))
    await feed(cb_update(UID, flt))
    assert any(r.endswith(":f:running") for r in paths(session))
    await feed(cb_update(UID, f"hub:unpin:{bid}"))
    assert not pins(ctx.db, UID)
    await feed(msg_update(UID, "/menu"))
    assert paths(session)[0] == "home:bots"


async def test_navigation_and_history(env):
    ctx, feed, session = env
    await feed(msg_update(UID, "/start"))
    for route, destinations in [
        ("hub:more", {"hub:search", "hub:favs", "ad:home", "home:market", "home:info", "home:partners", "contest:view"}),
        ("ad:home", {"ad:place", "ad:business", "ad:earn", "net:home", "hub:more"}),
        ("ad:place", {"ad:queue:0", "ad:mine:0", "ad:ledger:0", "ad:home"}),
        ("ad:home", {"ad:earn", "hub:more"}),
        ("ad:earn", {"ad:jobs:0", "ad:list:saved:new:0", "ad:history:0", "ad:wallet"}),
        ("ad:home", {"ad:business", "hub:more"}),
        ("ad:business", {"net:home", "mon:home:30", "hub:pick:earn:0"}),
    ]:
        event = cb_update(UID, route)
        data = event.model_dump(exclude_none=True)
        data["callback_query"]["message"]["message_id"] = 80
        await feed(type(event).model_validate(data))
        assert destinations <= set(paths(session)), route
        assert "home:main" in paths(session)
        assert "ad:settings" not in paths(session)
    await feed(cb_update(UID, "ad:home"))
    assert "hub:more" not in paths(session)


async def test_search_guards(env):
    ctx, feed, session = env
    await feed(msg_update(UID, "/start"))
    await feed(cb_update(UID, "hub:search"))
    await feed(cb_update(UID, "hub:add:ref:0"))
    assert not favorites(ctx.db, UID)
    await feed(cb_update(UID, "hub:cancel"))
    await feed(cb_update(UID, "hub:add:ref:0", chat={"type": "group", "id": -5}))
    assert not favorites(ctx.db, UID)
    await feed(cb_update(UID, "hub:search"))
    secret = "1000000:" + "K" * 35
    await feed(msg_update(UID, secret))
    assert secret not in session.texts()[-1]
    await feed(cb_update(UID, "hub:all"))
    assert "hub:found:1" in paths(session)
    await feed(cb_update(UID, "hub:found:1"))
    assert "hub:found:0" in paths(session)


def test_only_read_routes_in_history():
    assert "host" in matches("продлить")
    for route in (
        "b:1:delok",
        "b:1:start",
        "b:1:transfer_ok:100",
        "b:1:hbal:30",
        "ad:new",
        "hub:add:ref:0",
        "a:main",
        "rs:buy:1",
        "ad:open:0",
        "hub:pin:3",
        "ad:save:8",
        "b:3:unsell",
        "lp:c:3",
        "cab:wd",
    ):
        assert canonical(route) != route
    for k in INDEX:
        assert len(action(k).callback_data.encode()) <= 64


async def test_all_shortcuts_have_handlers(env):
    ctx, feed, session = env
    make(ctx, "clicker", 1)
    make(ctx, "starbot", 2)
    for k, item in INDEX.items():
        await feed(msg_update(UID, "/menu"))
        session.clear()
        await feed(cb_update(UID, action(k).callback_data))
        assert session.requests, k
        if "{id}" in item.route:
            destination = paths(session)[0]
            assert destination == item.route.format(id=2 if k == "auto" else 1, template="starbot" if k == "auto" else "clicker")
            session.clear()
            await feed(cb_update(UID, destination))
            assert session.requests, (k, destination)
        assert not any("устарел" in (x.text or "") for x in session.of(AnswerCallbackQuery)), k


async def test_search_return_page_and_cancel(env):
    ctx, feed, session = env
    bid = make(ctx, "starbot", 4)
    await feed(msg_update(UID, "/search подарки"))
    kb = session.of(SendMessage)[-1].reply_markup
    update = cb_update(UID, "hub:pick:auto:0")
    data = update.model_dump(exclude_none=True)
    data["callback_query"]["message"]["reply_markup"] = kb.model_dump(exclude_none=True)
    await feed(type(update).model_validate(data))
    assert "hub:found:0" in paths(session)
    await feed(cb_update(UID, f"b:{bid}:sell"))
    await feed(msg_update(UID, "/cancel"))
    assert f"b:{bid}:open" in paths(session)
    assert ctx.db.bot(bid)["sale_price"] is None


def test_search_phrases():
    for phrase, key in [
        ("как создать бота", "create"),
        ("где продлить хостинг бота", "host"),
        ("настроить выплаты", "auto"),
        ("хочу передать бота", "sale"),
        ("удалить бота", "sale"),
        ("приостановить", "action"),
    ]:
        assert key in matches(phrase)
    assert not matches("где как")
