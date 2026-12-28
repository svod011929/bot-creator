"""Real aiogram dispatcher regression, run before production is stopped."""
from aiogram.methods import SendMessage
from aiohttp.test_utils import TestServer

from child.__main__ import build_dispatcher as child_dispatcher
from child.core import ChildApp
from child.files import write_config
from child.sponsor_rotation import PASS_TTL
from tests.conftest import cb_update, msg_update
from tests.test_sponsor_request_logs import PF_KEY, SPONSOR_LINK, TG_KEY, FakePF, FakeTG


async def test_two_networks_and_old_callback_do_not_bypass_gate(tmp_path, bot, session):
    tg_api, pf_api = FakeTG(), FakePF()
    async with TestServer(tg_api.app()) as tg_server, TestServer(pf_api.app()) as pf_server:
        write_config(tmp_path, {
            'token': '42:TEST', 'template': 'refbot', 'owner_id': 1, 'username': 'kid_bot',
            'vip': False, 'creator_username': 'creator_bot', 'tgrass_key': TG_KEY,
            'tgrass_base_url': str(tg_server.make_url('')).rstrip('/'), 'piarflow_key': PF_KEY,
            'piarflow_base_url': str(pf_server.make_url('')).rstrip('/'),
        })
        app = ChildApp(tmp_path)
        dp = child_dispatcher(app)
        clock = [10000.0]
        app.sponsor_router.clock = lambda: clock[0]
        try:
            await dp.feed_update(bot, msg_update(10, '/start'))
            m = session.of(SendMessage)[-1]
            assert m.reply_markup.inline_keyboard[-1][0].callback_data == 'tg_chk'
            # Even an old manual-channel confirmation cannot bypass the sponsor batch.
            await dp.feed_update(bot, cb_update(10, 'chk_sub'))
            assert session.of(SendMessage)[-1].reply_markup.inline_keyboard[-1][0].callback_data == 'tg_chk'
            # A callback from the other network cannot prematurely open the menu.
            await dp.feed_update(bot, cb_update(10, 'pf_chk'))
            assert not app.db.one('SELECT 1 FROM tgrass_done')
            tg_api.subscribed.add(7)
            await dp.feed_update(bot, cb_update(10, 'tg_chk'))
            assert app.db.one('SELECT COUNT(*) FROM tgrass_done')[0] == 1
            await dp.feed_update(bot, cb_update(10, 'tg_chk'))
            assert app.db.one('SELECT COUNT(*) FROM tgrass_done')[0] == 1
            clock[0] += PASS_TTL
            await dp.feed_update(bot, msg_update(10, '/start'))
            assert session.of(SendMessage)[-1].reply_markup.inline_keyboard[-1][0].callback_data == 'pf_chk'
            pf_api.done[SPONSOR_LINK] = 'subscribed'
            await dp.feed_update(bot, cb_update(10, 'pf_chk'))
            assert app.db.one('SELECT COUNT(*) FROM pf_done WHERE counted=1')[0] == 1
        finally:
            await app.close_gates()
            app.db.conn.close()
