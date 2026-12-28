"""Dispatcher coverage of private delegated workspaces and root-only grant editing."""
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import staff_access as access
from creator.db import now
from tests.conftest import cb_update, msg_update
from tests.test_admin_panel import seed_bots
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401

STAFF = 810


def latest(session):
    return next(m for m in reversed(session.requests) if isinstance(m, (SendMessage, EditMessageText)))


def paths(session):
    return [b.callback_data for row in latest(session).reply_markup.inline_keyboard for b in row if b.callback_data]


def button(session, suffix):
    return next(p for p in paths(session) if p.endswith(suffix))


def assign(ctx, mask, rev=0, until=None):
    ctx.db.upsert_user(STAFF, "staff", "Staff member")
    return access.save_grant(ctx.db, ctx.cfg, ADMIN, STAFF, mask, rev, until)


def group_callback(uid, path):
    data = cb_update(uid, path).model_dump(by_alias=True, exclude_none=True)
    data["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    return Update.model_validate(data)


async def test_root_editor_preview_confirm_and_role_menu(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(STAFF, "/start"))
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:g:settings"))
    assert "a:staff:0" in paths(session)
    await feed(cb_update(ADMIN, "a:staff:0"))
    assert "Команда и права" in latest(session).text
    await feed(cb_update(ADMIN, "a:staff:new"))
    await feed(msg_update(ADMIN, str(STAFF)))
    old_save = button(session, ":save")
    await feed(cb_update(ADMIN, button(session, ":preset_support")))
    assert not ctx.staff_mask(STAFF)
    await feed(cb_update(ADMIN, old_save))
    assert "устарел" in session.of(AnswerCallbackQuery)[-1].text
    await feed(cb_update(ADMIN, button(session, ":toggle_8")))
    await feed(cb_update(ADMIN, button(session, ":duration_1d")))
    confirm = button(session, ":save")
    await feed(cb_update(ADMIN, confirm))
    assert ctx.staff_mask(STAFF) == access.SUPPORT | access.ANALYTICS
    assert not ctx.is_admin(STAFF) and ctx.cfg.approver == ADMIN
    assert now() < access.get_grant(ctx.db, STAFF).expires_at <= now() + 86400
    await feed(cb_update(ADMIN, confirm))
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='staff_access'") == 1
    await feed(msg_update(STAFF, "/start"))
    assert any(b.text == "🛠 Админ-панель" for r in latest(session).reply_markup.inline_keyboard for b in r)
    await feed(msg_update(STAFF, "/admin"))
    assert "Рабочая панель сотрудника" in latest(session).text
    assert set(paths(session)) == {"staff:users:0:all", "staff:analytics","home:main"}


async def test_staff_cannot_use_legacy_admin_actions_or_escalate(env):  # noqa: F811
    ctx, feed, session = env
    assign(ctx, access.ALL)
    bid = seed_bots(ctx, 1, owner=OWNER)[0]
    balance = ctx.db.user(OWNER)["balance"]
    before = ctx.db.admin_actions_count()
    session.clear()
    for path in ("a:main", "a:prices", "a:cash", "a:obligations", "a:bc", "a:wd:0", "ik:home", "src:home",
                 "a:staff:0", f"a:staff:edit:{STAFF}", f"a:uban:{OWNER}", f"a:ubal:{OWNER}",
                 f"a:bot:{bid}:del", "a:contest:new", "a:bl:list", "a:restartall:yes", "staff:bot:1:del"):
        await feed(cb_update(STAFF, path))
    assert not session.of(EditMessageText)
    assert not session.of(SendMessage)
    assert ctx.db.admin_actions_count() == before
    assert ctx.db.user(OWNER)["balance"] == balance and not ctx.db.user(OWNER)["banned"]
    assert not ctx.db.bot(bid)["deleted"]


async def test_role_specific_route_and_lookup_recheck(env):  # noqa: F811
    ctx, feed, session = env
    assign(ctx, access.SUPPORT)
    seed_bots(ctx, 1, owner=OWNER)
    session.clear()
    await feed(cb_update(STAFF, "staff:bots:0:all"))
    assert not session.of(EditMessageText)
    await feed(cb_update(STAFF, "staff:users:0:all"))
    assert "Каталог клиентов" in latest(session).text
    await feed(cb_update(STAFF, f"staff:user:{OWNER}"))
    assert "Карточка клиента" in latest(session).text and "Баланс" not in latest(session).text
    await feed(cb_update(STAFF, "staff:find:users"))
    assign(ctx, access.ANALYTICS, rev=1)
    session.clear()
    await feed(msg_update(STAFF, str(OWNER)))
    assert not any("Результаты поиска" in t for t in session.texts())
    await feed(cb_update(STAFF, f"staff:user:{OWNER}"))
    assert not session.of(EditMessageText)
    await feed(cb_update(STAFF, "staff:analytics"))
    assert "Общая аналитика" in latest(session).text


async def test_staff_data_projection_and_finance_are_isolated(env):  # noqa: F811
    ctx, feed, session = env
    assign(ctx, access.OPERATIONS | access.FINANCE)
    bid = seed_bots(ctx, 1, owner=OWNER)[0]
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET token='private-marker',last_error='raw-secret' WHERE id=?", (bid,))
    await feed(cb_update(STAFF, f"staff:bot:{bid}"))
    assert "Карточка бота" in latest(session).text
    assert "private-marker" not in latest(session).text and "raw-secret" not in latest(session).text
    assert all(p.startswith("staff:") for p in paths(session))
    await feed(cb_update(STAFF, "staff:finance:30"))
    assert "Финансовые отчёты" in latest(session).text
    assert all(p.startswith("staff:") for p in paths(session))
    session.clear()
    await feed(cb_update(STAFF, f"staff:user:{OWNER}"))
    assert not session.of(EditMessageText)


async def test_revocation_removes_menu_and_rejects_old_buttons(env):  # noqa: F811
    ctx, feed, session = env
    assign(ctx, access.ALL)
    await feed(cb_update(ADMIN, f"a:staff:edit:{STAFF}"))
    await feed(cb_update(ADMIN, button(session, ":revoke")))
    await feed(cb_update(ADMIN, button(session, ":save")))
    assert not ctx.staff_mask(STAFF)
    session.clear()
    await feed(cb_update(STAFF, "staff:finance:7"))
    assert not session.of(EditMessageText)
    await feed(msg_update(STAFF, "/start"))
    assert all(b.text != "🛠 Админ-панель" for r in latest(session).reply_markup.inline_keyboard for b in r)


async def test_groups_and_foreign_private_chats_denied(env):  # noqa: F811
    ctx, feed, session = env
    assign(ctx, access.ALL)
    session.clear()
    for uid, path in [(STAFF, "staff:analytics"), (ADMIN, "a:staff:0"), (ADMIN, "a:bl:list"),
                      (ADMIN, "a:contest:new")]:
        await feed(group_callback(uid, path))
    data = cb_update(STAFF, "staff:finance:7").model_dump(by_alias=True, exclude_none=True)
    data["callback_query"]["message"]["chat"] = {"id": OWNER, "type": "private"}
    await feed(Update.model_validate(data))
    assert not session.of(EditMessageText) and not session.of(SendMessage)


async def test_reserved_account_and_concurrent_root_edit(env):  # noqa: F811
    ctx, feed, session = env
    assign(ctx, access.SUPPORT)
    await feed(cb_update(ADMIN, f"a:staff:edit:{ADMIN}"))
    assert "конфигурацией сервера" in latest(session).text
    await feed(cb_update(ADMIN, f"a:staff:edit:{STAFF}"))
    await feed(cb_update(ADMIN, button(session, ":preset_ops")))
    confirm = button(session, ":save")
    ctx.cfg.admin_ids.add(999)
    access.save_grant(ctx.db, ctx.cfg, 999, STAFF, access.FINANCE, 1, None)
    await feed(cb_update(ADMIN, confirm))
    assert "уже изменены" in session.of(AnswerCallbackQuery)[-1].text
    assert ctx.staff_mask(STAFF) == access.FINANCE


async def test_expired_role_denies_open_workspace(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.upsert_user(STAFF, "staff", "Staff")
    access.save_grant(ctx.db, ctx.cfg, ADMIN, STAFF, access.ALL, 0, now() - 10, ts=now() - 20)
    session.clear()
    await feed(msg_update(STAFF, "/admin"))
    await feed(cb_update(STAFF, "staff:analytics"))
    assert not session.of(EditMessageText) and not session.of(SendMessage)
