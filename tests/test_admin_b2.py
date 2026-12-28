"""Private 7B.2 routes exercised on a local dispatcher and a disposable SQLite database."""

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import admin_desk as desk
from creator import admin_navigation as nav
from creator.handlers.admin import PRICE_GROUPS, _sections
from creator.menu_history import SAFE
from creator.staff_access import ALL, save_grant
from tests.conftest import cb_update, msg_update
from tests.test_admin_navigation_ui import latest, paths
from tests.test_admin_panel import seed_bots
from tests.test_creator_flow import ADMIN, OWNER
from tests.test_creator_flow import env as base

env = base


def same(path, uid=ADMIN, mid=11):
    raw = cb_update(uid, path).model_dump(exclude_none=True)
    raw["callback_query"]["message"]["message_id"] = mid
    return Update.model_validate(raw)


def test_all_routes_compact():
    groups = nav.sections(approver=True, tgrass=True, piarflow=True, webhooks=True, mgram=True)
    catalog = desk.catalog(groups)
    assert {"a:wd:0", "a:tg", "a:pf", "a:whhub", "a:mg", "net:admin", "ad:settings", "a:staff:0"} <= catalog.keys()
    for name, group in groups.items():
        rows = group.rows + (nav.footer(name),)
        assert len(rows) <= 6
        assert all(len(r) <= 2 for r in rows)
    for k in catalog:
        assert len(f"a:desk:add:999:{k}".encode()) <= 64
    for target in ("a:restartall", "a:cleanup", "a:bot:1:del", "a:uban:2", "a:price:PRICE_CLICKER", "a:mass:stop"):
        assert target not in catalog and not SAFE.fullmatch(target)
    assert "a:prices" in desk.find(catalog, "цена шаблона")
    assert "a:staff:0" in desk.find(catalog, "права")
    assert "a:bc" in desk.find(catalog, "рассылка")


async def test_visible_desk_buttons_dispatch(env):
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/admin"))
    groups = _sections(ctx, ADMIN)
    targets = set(desk.catalog(groups))
    for k in groups:
        if k not in ("people", "tools", "maintenance"):
            targets.add("a:g:" + k)
    targets.update(["a:desk:queue", "a:desk:find", "a:sections", "a:desk:favs"])
    for route in sorted(targets):
        await feed(cb_update(ADMIN, "a:main"))
        session.clear()
        await feed(cb_update(ADMIN, route))
        assert session.requests, route
        assert not any("устарел" in (r.text or "") or "Нет доступа" in (r.text or "") for r in session.of(AnswerCallbackQuery)), (
            route
        )
    assert not ctx.db.scalar("SELECT count(*) FROM admin_actions")
    assert not ctx.db.scalar("SELECT count(*) FROM ad_campaigns")


async def test_paths_pins_and_role_changes(env):
    ctx, feed, session = env
    ctx.cfg.withdraw_approver_id = ADMIN
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:desk:find"))
    await feed(msg_update(ADMIN, "комиссия"))
    assert "a:prices" in paths(session)
    for k in ("a:prices", "a:wd:0", "a:diag", "a:staff:0", "a:alog:0"):
        await feed(cb_update(ADMIN, "a:desk:add:0:" + k))
    await feed(cb_update(ADMIN, "a:main"))
    assert {"a:prices", "a:wd:0", "a:diag", "a:staff:0"} <= paths(session)
    assert "a:alog:0" not in paths(session)
    ctx.cfg.admin_ids.add(OWNER)
    ctx.cfg.withdraw_approver_id = OWNER
    await feed(cb_update(ADMIN, "a:main"))
    assert "a:wd:0" not in paths(session)
    await feed(cb_update(ADMIN, "a:desk:drop:a:diag"))
    await feed(cb_update(ADMIN, "a:desk:add:0:a:restartall"))
    await feed(cb_update(ADMIN, "a:main"))
    assert not {"a:restartall", "a:diag"} & paths(session)
    await feed(msg_update(OWNER, "/admin"))
    assert "a:prices" not in paths(session)
    assert ctx.db.kv_get(f"ui7b:admin:{OWNER}") is None


async def test_role_guards_and_revoked_search(env):
    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    save_grant(ctx.db, ctx.cfg, ADMIN, OWNER, ALL, 0, None)
    session.clear()
    for route in (
        "a:desk:find",
        "a:desk:queue",
        "a:desk:add:0:a:prices",
        "a:desk:favs",
        "a:tariff:0",
        "a:manage:user:100",
        "a:filter:users:0:all",
        "a:manage:bot:1",
        "a:sections",
    ):
        await feed(cb_update(OWNER, route))
        await feed(cb_update(ADMIN, route, chat={"id": -5, "type": "group"}))
    assert not session.of(EditMessageText) and not session.of(SendMessage)
    assert not ctx.db.kv_get(f"ui7b:admin:{OWNER}")
    await feed(cb_update(ADMIN, "a:desk:find"))
    ctx.cfg.admin_ids.remove(ADMIN)
    session.clear()
    await feed(msg_update(ADMIN, "тарифы"))
    assert not session.of(SendMessage)


async def test_queues_scoped_and_read_only(env):
    ctx, feed, session = env
    ctx.cfg.withdraw_approver_id = ADMIN
    ctx.cfg.admin_ids.add(OWNER)
    seed_bots(ctx, 2, status="error")
    await feed(msg_update(ADMIN, "/start"))
    with ctx.db.tx() as c:
        c.execute(
            "INSERT INTO withdrawal_requests(user_id,amount,fee,net,method,details,created_at) "
            "VALUES (100,100,0,100,'card','PRIVATE',1)"
        )
        c.execute(
            "INSERT INTO ad_campaigns(client,nonce,kind,title,url,brief,proof,reward,fee,qty,created) "
            "VALUES(100,'n','bot','test','url','brief','text',10,0,10,1)"
        )
    changes = ctx.db.conn.total_changes
    await feed(same("a:desk:queue"))
    assert {"a:wd:0", "ad:mod:0", "a:attention:0:error"} <= paths(session)
    assert "PRIVATE" not in str(latest(session))
    await feed(same("ad:mod:0"))
    assert {"a:desk:queue", "ad:card:1", "a:main"} <= paths(session)
    await feed(same("a:desk:queue"))
    await feed(same("a:attention:0:error"))
    assert "a:desk:queue" in paths(session)
    await feed(same("a:desk:queue", OWNER))
    assert "a:wd:0" not in paths(session)
    assert changes == ctx.db.conn.total_changes


async def test_history_returns_to_exact_page_and_filters(env):
    ctx, feed, session = env
    ids = seed_bots(ctx, 16, status="error")
    await feed(same("a:bots:1:error"))
    assert "a:filter:bots:1:error" in paths(session)
    await feed(same("a:filter:bots:1:error"))
    assert "a:bots:1:error" in paths(session)
    await feed(same("a:bots:1:error"))
    await feed(same("a:bot:" + str(ids[0])))
    assert "a:bots:1:error" in paths(session)
    await feed(same("a:bot:" + str(ids[0]), mid=75))
    assert "a:bots:1:error" not in paths(session)
    await feed(same("a:sections"))
    await feed(same("a:desk:page:1"))
    await feed(same("a:prices"))
    assert "a:desk:page:1" in paths(session)


async def test_cancel_tariff_returns_without_writing(env):
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:prices"))
    visible = paths(session)
    for i, (_, keys) in enumerate(PRICE_GROUPS[:5]):
        assert f"a:tariff:{i}" in visible
        await feed(cb_update(ADMIN, f"a:tariff:{i}"))
        assert all(f"a:price:{key}" in paths(session) for key in keys)
    before = ctx.template_price("clicker")
    await feed(cb_update(ADMIN, "a:price:PRICE_CLICKER"))
    assert "a:tariff:0" in paths(session)
    await feed(cb_update(ADMIN, "a:tariff:0"))
    await feed(msg_update(ADMIN, "55"))
    assert ctx.template_price("clicker") == before


async def test_destructive_controls_isolated_and_replays_inert(env):
    ctx, feed, session = env
    bid = seed_bots(ctx, 1)[0]
    await feed(same(f"a:user:{OWNER}"))
    assert not {f"a:uban:{OWNER}", f"a:ubal:{OWNER}"} & paths(session)
    await feed(same(f"a:manage:user:{OWNER}"))
    await feed(same(f"a:uban:{OWNER}"))
    confirm = next(p for p in paths(session) if p.startswith("a:uban:"))
    assert not ctx.db.user(OWNER)["banned"]
    await feed(same(confirm))
    await feed(same(confirm))
    assert ctx.db.user(OWNER)["banned"] == 1
    assert ctx.db.scalar("SELECT count(*) FROM admin_actions WHERE action='ban'") == 1
    await feed(same(f"a:bot:{bid}"))
    assert f"a:bot:{bid}:delask" not in paths(session)
    await feed(same(f"a:bot:{bid}:del"))
    confirm = next(p for p in paths(session) if ":del:" in p)
    assert ctx.db.bot(bid)
    await feed(same(f"a:manage:bot:{bid}"))
    await feed(same(confirm))
    assert ctx.db.bot(bid)
