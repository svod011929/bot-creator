"""Task-center navigation through the real child dispatcher (no Telegram network)."""
from aiogram.methods import EditMessageText, SendMessage
from aiohttp.test_utils import TestServer

from child.__main__ import build_dispatcher
from child.core import ChildApp
from child.files import write_config
from child.task_center import BUDGET_KEY, REWARD_KEY
from tests.conftest import cb_update, msg_update
from tests.test_task_center_7a3 import Provider


async def test_voluntary_center_dispatcher_private_and_idempotent(tmp_path, bot, session):
    provider = Provider()
    async with TestServer(provider.app()) as server:
        write_config(tmp_path, {'token': '42:TEST', 'template': 'starbot', 'owner_id': 1, 'username': 'kid_bot',
                               'tgrass_key': 'fixture', 'tgrass_tasks_available': True,
                               'tgrass_base_url': str(server.make_url('')).rstrip('/')})
        app = ChildApp(tmp_path)
        dp = build_dispatcher(app)
        app.set(REWARD_KEY, 0.25)
        app.set(BUDGET_KEY, 1)
        app.db.upsert_user(100, None, 'U', None)
        app.db.upsert_user(101, None, 'Other', None)
        # Simulate previously cleared mandatory gate, without using the optional inventory.
        for uid in (100, 101):
            app.sponsor_router._save(uid, 'tgrass', passed=app.sponsor_router.clock() + 600)
        try:
            await dp.feed_update(bot, msg_update(100, '/profile'))
            assert any(b.callback_data == 'tc:open' for row in session.of(SendMessage)[-1].reply_markup.inline_keyboard
                       for b in row)
            await dp.feed_update(bot, cb_update(100, 'tc:open'))
            assert any(b.callback_data == 'tc:check:1' for row in session.of(EditMessageText)[-1].reply_markup.inline_keyboard
                       for b in row)
            await dp.feed_update(bot, cb_update(100, 'tc:check:1', chat={'id': -100, 'type': 'group'}))
            assert app.db.user(100)['balance'] == 0
            await dp.feed_update(bot, cb_update(101, 'tc:check:1'))
            assert app.db.user(101)['balance'] == 0
            await dp.feed_update(bot, cb_update(100, 'tc:check:1'))
            await dp.feed_update(bot, cb_update(100, 'tc:check:1'))
            assert app.db.user(100)['balance'] == 25
            assert app.db.scalar('SELECT COUNT(*) FROM tgrass_done') == 1
        finally:
            await app.close_gates()
            app.db.conn.close()
