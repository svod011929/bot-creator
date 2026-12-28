from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from child import ads as a
from creator import ad_network as net
from creator import income_center, op22
from tests.test_creator_flow import ADMIN, BUYER, OWNER, REFERRER
from tests.test_creator_flow import env as fixture
from tests.test_network20 import draft, prepare

env = fixture


async def launch_op(env):
    x, bid = await prepare(env)
    net.configure(x.db, bid, REFERRER, "opon")
    d = draft("optest", 2, network=True, reward=800, fee=200)
    d.update(kind="channel", url="https://t.me/channel", proof="auto", op=True)
    cid = a.create(x.db, OWNER, d)
    a.change(x, ADMIN, cid, "accept", chat=-100123)
    bot = NS(id=999, get_chat=AsyncMock(return_value=NS(id=-100123)))
    bot.status = "left"
    bot.get_chat_member = AsyncMock(side_effect=lambda chat, u: NS(status="administrator" if u == 999 else bot.status))
    return x, bid, cid, bot


async def test_op(env):
    x, bid, cid, bot = await launch_op(env)
    db = x.db
    assert not net.distribute(db, bid, BUYER)
    assert await op22.gate(db, bid, BUYER, bot) == "https://t.me/channel"
    bot.status = "member"
    for _ in range(2):
        assert not await op22.gate(db, bid, BUYER, bot)
    assert income_center.snapshot(db.raw, REFERRER, "7")[0].net == 800
    assert income_center.platform(db.raw, "7")["total"] == "10 ₽"
    db.exec("UPDATE op_visit SET checked=0")
    bot.status = "left"
    assert await op22.gate(db, bid, BUYER, bot)
    assert db.scalar("select count(lost) from op_paid") == 1
    assert a.change(x, OWNER, cid, "close") == 1000


async def test_existing(env):
    x, bid, cid, bot = await launch_op(env)
    bot.status = "member"
    assert not await op22.gate(x.db, bid, BUYER, bot)
    assert a.change(x, OWNER, cid, "close") == 2000


async def test_ui(env):
    from aiogram.methods import SendMessage

    from tests.conftest import cb_update, msg_update

    ctx, feed, session = env
    x, bid = await prepare(env)
    await feed(cb_update(REFERRER, f"net:opon:{bid}"))
    assert x.db.scalar("select count(*) from op_sites") == 1
    await feed(cb_update(OWNER, "net:op"))
    for text in ("Канал", "@channel", "Подписка", "10 2"):
        await feed(msg_update(OWNER, text))
    req = session.of(SendMessage)[-1]
    assert "Владельцу" in req.text
    await feed(cb_update(OWNER, req.reply_markup.inline_keyboard[0][0].callback_data))
    assert x.db.scalar("select count(*) from op_orders") == 1


async def test_real_route(env, bot, monkeypatch):
    from aiogram.methods import SendMessage

    from child.__main__ import build_dispatcher
    from child.core import ChildApp
    from child.sponsor_proxy import SponsorProxy
    from tests.conftest import cb_update, msg_update
    from tests.test_network20 import proxy

    ctx, feed, session = env
    x, bid, cid, fake = await launch_op(env)
    await feed(cb_update(REFERRER, f"net:opon:{bid}"))

    async def transport(self, provider, path, body):
        return await proxy(ctx, self.token, body)

    async def check(state, db, b, u):
        return await op22.gate(db, b, u, fake)

    monkeypatch.setattr(SponsorProxy, "post", transport)
    monkeypatch.setattr(op22, "check", check)
    app = ChildApp(ctx.sup.bot_dir(bid))
    dp = build_dispatcher(app)
    await dp.feed_update(bot, msg_update(BUYER, "/start"))
    assert "спонсора" in session.of(SendMessage)[-1].text
    fake.status = "member"
    await dp.feed_update(bot, msg_update(BUYER, "/start"))
    assert x.db.scalar("SELECT count(*) FROM op_paid") == 1
    assert app.db.user(BUYER)
    app.db.conn.close()
