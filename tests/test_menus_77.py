from aiogram.methods import EditMessageText, SendMessage, SendPhoto

from child.db import now
from creator.handlers.mgram import minimum
from tests.conftest import cb_update, msg_update
from tests.test_admin_panel import seed_bots
from tests.test_child_bots import OWNER as CHILD_OWNER
from tests.test_child_bots import A, make
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401
from tests.test_mgram_admin import add_bot
from tests.test_microtasks import _task


def links(msg):
    return [b.callback_data for row in msg.reply_markup.inline_keyboard for b in row]


async def test_archive_review_and_photo(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    await feed(msg_update(A, "/start"))
    assert "tc:open" in links(session.of(SendMessage)[-1])
    await feed(msg_update(CHILD_OWNER, "/start"))
    assert "tc:open" in links(session.of(SendMessage)[-1])
    await feed(msg_update(CHILD_OWNER, "📋 Задания"))
    assert "mt:source" in links(session.of(SendMessage)[-1])
    await feed(cb_update(CHILD_OWNER, "mt:source"))
    assert "Factory" in session.of(EditMessageText)[-1].text
    _task(app.db, proof='["photo"]')
    app.db.exec("INSERT INTO micro_submissions(user_id,task_id,proof,status,created_at) VALUES(?,1,?,'pending',?)",
                A, "AgAC_fake_photo_12345", now())
    await feed(cb_update(A, "mt:delete:1"))
    assert app.db.scalar("SELECT is_active FROM micro_tasks") == 1
    await feed(cb_update(CHILD_OWNER, "mt:remove:1"))
    assert "mt:delete:1" in links(session.of(EditMessageText)[-1])
    await feed(cb_update(CHILD_OWNER, "mt:delete:1"))
    await feed(cb_update(CHILD_OWNER, "mt:toggle:1"))
    assert app.db.scalar("SELECT is_active FROM micro_tasks") == 0
    await feed(cb_update(CHILD_OWNER, "mt:qview:1"))
    assert session.of(SendPhoto)[-1].photo == "AgAC_fake_photo_12345"
    for _ in range(2):
        await feed(cb_update(CHILD_OWNER, "mt:ok:1"))
        assert app.db.user(A)["balance"] == 10
        assert "mt:admin:queue:0" in links(session.of(EditMessageText)[-1])
    await feed(cb_update(CHILD_OWNER, "mt:restore:1"))
    assert not app.db.scalar("SELECT COUNT(*) FROM micro_archive")
    await feed(cb_update(CHILD_OWNER, "mt:toggle:1"))
    assert app.db.scalar("SELECT is_active FROM micro_tasks") == 1
    app.db.conn.close()


async def test_minimum(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "fixture"
    bid = add_bot(ctx, 22)
    assert minimum(ctx) == 50
    await feed(cb_update(OWNER, "a:mg:min"))
    await feed(msg_update(OWNER, "1"))
    assert minimum(ctx) == 50
    await feed(cb_update(ADMIN, "a:mg:min"))
    await feed(msg_update(ADMIN, "-1"))
    assert minimum(ctx) == 50
    await feed(msg_update(ADMIN, "20"))
    assert minimum(ctx) == 20
    await feed(cb_update(ADMIN, f"a:mg:b:{bid}"))
    assert f"a:mg:go:{bid}:o" in links(session.of(EditMessageText)[-1])


async def test_filtered_return(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 24)
    for route in ("a:g:bots", "a:bots:1:clicker", f"a:bot:{ids[10]}"):
        update = cb_update(ADMIN, route)
        object.__setattr__(update.callback_query.message, "message_id", 7701)
        await feed(update)
    assert "a:bots:1:clicker" in links(session.of(EditMessageText)[-1])


async def test_owner_own_proof_and_reclick(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    await feed(msg_update(CHILD_OWNER, "/start"))
    _task(app.db, proof='["photo"]')
    await feed(cb_update(CHILD_OWNER, "mt:do:1"))
    await feed(msg_update(CHILD_OWNER, photo=[dict(file_id="AgAC_demo_image_0001", file_unique_id="u", width=50, height=50)]))
    await feed(cb_update(CHILD_OWNER, "mt:qview:1"))
    assert session.of(SendPhoto)[-1].photo == "AgAC_demo_image_0001"
    for _ in range(2):
        await feed(cb_update(CHILD_OWNER, "mt:ok:1"))
        assert app.db.user(CHILD_OWNER)["balance"] == 10
    app.db.conn.close()
