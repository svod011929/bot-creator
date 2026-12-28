from aiogram.methods import EditMessageText, SendMessage
from aiohttp.test_utils import TestServer

from child.__main__ import build_dispatcher
from child.core import ChildApp
from child.files import write_config
from child.task_center import BUDGET_KEY, REWARD_KEY
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, make
from tests.test_task_center_7a3 import Provider


def callbacks(page):
    return [b.callback_data for row in page.reply_markup.inline_keyboard for b in row]


async def test_wizard_and_access(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "mt:source"))
    assert "Factory" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, "mt:create"))
    await feed(msg_update(OWNER, "Отзыв"))
    await feed(cb_update(OWNER, "mt:skip"))
    await feed(msg_update(OWNER, "1,50"))
    for data in ("mt:proof:photo", "mt:appr:manual", "mt:rep:once", "mt:save"):
        await feed(cb_update(OWNER, data))
    row = app.db.one("SELECT * FROM micro_tasks")
    assert row["reward"] == 150 and row["approval_mode"] == "manual" and "photo" in row["proof_types"]
    await feed(msg_update(A, "/start"))
    before = len(session.of(EditMessageText))
    await feed(cb_update(A, "mt:source"))
    assert len(session.of(EditMessageText)) == before
    app.db.conn.close()


async def test_tgrass_without_local_tasks(tmp_path, bot, session):
    async with TestServer(Provider().app()) as server:
        write_config(tmp_path, {"token": "42:TEST", "template": "microtasks", "owner_id": OWNER, "username": "kid_bot",
                                "tgrass_key": "fixture", "tgrass_tasks_available": True,
                                "tgrass_base_url": str(server.make_url("")).rstrip("/")})
        app = ChildApp(tmp_path)
        dp = build_dispatcher(app)
        try:
            app.set(REWARD_KEY, 0.25)
            app.set(BUDGET_KEY, 1)
            app.db.upsert_user(A, None, "A", None)
            app.sponsor_router._save(A, "tgrass", passed=app.sponsor_router.clock() + 600)
            assert "tc:open" in callbacks(type("Page", (), {"reply_markup": app.menu(A)}))
            await dp.feed_update(bot, msg_update(A, "📋 Задания"))
            assert "tc:open" in callbacks(session.of(SendMessage)[-1])
            await dp.feed_update(bot, cb_update(A, "tc:open"))
            assert "tc:check:1" in callbacks(session.of(EditMessageText)[-1])
            await dp.feed_update(bot, cb_update(A, "tc:check:1"))
            assert app.db.user(A)["balance"] == 25
        finally:
            await app.close_gates()
            app.db.conn.close()
