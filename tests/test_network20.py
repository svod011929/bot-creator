import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import SendMessage

from child import ads as a
from child.__main__ import build_dispatcher
from child.core import ChildApp
from child.files import read_config
from child.sponsor_proxy import SponsorProxy
from creator import ad_network as net
from creator import sponsor_tasks, withdrawals
from creator.db import DB
from creator.exchange import Exchange
from creator.finance_obligations import obligations
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, BUYER, OWNER, REFERRER
from tests.test_creator_flow import env as network_env
from tests.test_exchange19 import draft, seed

env = network_env


async def prepare(env, key="refbot", owner=REFERRER):
    ctx, feed, _ = env
    x = await seed(env)
    await feed(cb_update(ADMIN, "net:switch:1"))
    bid = add_bot(ctx, owner, key)
    await feed(cb_update(owner, f"net:join:{bid}"))
    assert net.site(x.db, bid, owner)
    return x, bid


def add_bot(ctx, owner, key):
    did = ctx.db.create_draft(owner, key, "42:TEST", "my_bot", "project")
    bid = ctx.db.materialize_draft(did, 100)
    ctx.db.update_bot(bid, status="running")
    return bid


def launch(x, nonce="abc", qty=2, auto=False):
    d = draft(nonce, qty, network=True, reward=750, fee=250)
    if auto:
        d.update(kind="channel", url="https://t.me/channel", proof="auto")
    cid = a.create(x.db, OWNER, d)
    a.change(x, ADMIN, cid, "accept", chat=-100123 if auto else None)
    return cid


async def proxy(ctx, key, body):
    req = SimpleNamespace(
        app={sponsor_tasks.STATE: sponsor_tasks.State(ctx.cfg, ctx.db)},
        headers={"Authorization": "Bearer " + key},
        match_info={"provider": "network", "path": "offers"},
        json=AsyncMock(return_value=body),
    )
    res = await sponsor_tasks._request(req)
    return res.status, json.loads(res.body), None


@pytest.mark.parametrize("key", net.TEMPLATES)
async def test_ui_network(env, key, bot, monkeypatch):
    ctx, feed, session = env
    x, bid = await prepare(env, key)
    await feed(msg_update(REFERRER, "/network"))
    assert "Сеть Креатора" in session.texts()[-1]
    await feed(cb_update(OWNER, "net:new"))
    await feed(cb_update(OWNER, "net:kind:other"))
    for text in ("Кампания", "-", "Напишите ответ"):
        await feed(msg_update(OWNER, text))
    await feed(cb_update(OWNER, "ad:text"))
    await feed(msg_update(OWNER, "10 2"))
    request = session.of(SendMessage)[-1]
    assert "20 ₽" in request.text and "7.5" in request.text.replace(",", ".")
    await feed(cb_update(OWNER, request.reply_markup.inline_keyboard[0][0].callback_data))
    await feed(cb_update(ADMIN, "ad:accept:1"))
    assert a.campaign(x.db, 1)["status"] == "live"
    assert not x.browse(BUYER, "all", "new", 0)

    async def transport(self, provider, path, body):
        assert provider == "network" and path == "/offers"
        return await proxy(ctx, self.token, body)

    monkeypatch.setattr(SponsorProxy, "post", transport)
    app = ChildApp(ctx.sup.bot_dir(bid))
    dp = build_dispatcher(app)
    await dp.feed_update(bot, msg_update(BUYER, "/start"))
    await dp.feed_update(bot, msg_update(BUYER, "/earn"))
    links = [k.url for row in session.of(SendMessage)[-1].reply_markup.inline_keyboard for k in row if k.url and "net_" in k.url]
    assert len(links) == 1
    token = links[0].split("net_")[-1]
    await feed(msg_update(BUYER, "/start net_" + token))
    await feed(cb_update(BUYER, "net:take:" + token))
    await feed(cb_update(BUYER, "ad:work:1"))
    await feed(msg_update(BUYER, "Ответ"))
    await feed(cb_update(OWNER, "ad:pay:1"))
    await feed(cb_update(OWNER, "ad:pay:1"))
    assert withdrawals.available(ctx.db, BUYER).available == 750
    assert withdrawals.available(ctx.db, REFERRER).available == 200
    assert ctx.db.scalar("SELECT sum(amount) FROM exchange_fees") == 50
    assert app.db.user(BUYER)["balance"] == 0
    assert a.change(x, OWNER, 1, "close") == 1000
    assert obligations(ctx.db).exchange_reserve_kop == 0
    await feed(cb_update(REFERRER, f"net:leave:{bid}"))
    assert "network_key" not in read_config(app.dir)
    app.db.conn.close()


@pytest.mark.parametrize("gross", [100, 101, 110, 199, 12345, 1000000000])
def test_round(gross):
    w, o, f = net.split(gross)
    assert w + o + f == gross
    assert o == (gross * 20 + 50) // 100 and f == (gross * 5 + 50) // 100


async def test_auth_filters_transfer(env):
    ctx, feed, _ = env
    x, bid = await prepare(env)
    cid = launch(x)
    assert (await proxy(ctx, "bad", {"uid": BUYER}))[0] == 404
    assert not net.distribute(x.db, bid, REFERRER)
    assert not net.distribute(x.db, bid, OWNER)
    await feed(cb_update(BUYER, f"net:leave:{bid}"))
    assert net.site(x.db, bid, REFERRER)
    net.configure(x.db, bid, REFERRER, "auto")
    assert not net.distribute(x.db, bid, BUYER)
    net.configure(x.db, bid, REFERRER, "any")
    net.configure(x.db, bid, REFERRER, "min500")
    assert not net.distribute(x.db, bid, BUYER)
    net.configure(x.db, bid, REFERRER, "min100")
    token = net.distribute(x.db, bid, BUYER)[0]["ticket"]
    with pytest.raises(a.Invalid):
        net.activate(x.db, ADMIN, token)
    with pytest.raises(a.Invalid):
        a.report(x, BUYER, cid, "without opening")
    net.activate(x.db, BUYER, token)
    sid = a.report(x, BUYER, cid, "test")
    ctx.db.update_bot(bid, owner_id=ADMIN)
    assert not net.site(x.db, bid, ADMIN)
    a.decide(x, OWNER, sid, True)
    assert ctx.db.user(REFERRER)["balance"] == 200 and ctx.db.user(ADMIN)["balance"] == 0


async def test_two_sites_auto(env):
    ctx, feed, _ = env
    x, bid = await prepare(env)
    other = add_bot(ctx, ADMIN, "clicker")
    net.configure(x.db, other, ADMIN, "join")
    cid = launch(x, auto=True)
    t1 = net.distribute(x.db, bid, BUYER)[0]["ticket"]
    t2 = net.distribute(x.db, other, BUYER)[0]["ticket"]
    await feed(cb_update(BUYER, "net:take:" + t1))
    with pytest.raises(a.Invalid):
        net.activate(x.db, BUYER, t2)
    await feed(cb_update(BUYER, f"ad:work:{cid}"))
    assert not net.distribute(x.db, other, BUYER)
    assert ctx.db.user(REFERRER)["balance"] == 200 and ctx.db.user(ADMIN)["balance"] == 0
    assert ctx.db.user(BUYER)["balance"] == 750


async def test_cancel_pending_and_expiry(env):
    ctx, feed, _ = env
    x, bid = await prepare(env)
    cid = launch(x)
    token = net.distribute(x.db, bid, BUYER)[0]["ticket"]
    x.db.exec("UPDATE net_links SET expires=1")
    with pytest.raises(a.Invalid):
        net.activate(x.db, BUYER, token)
    net.activate(x.db, BUYER, net.distribute(x.db, bid, BUYER)[0]["ticket"])
    await feed(cb_update(ADMIN, "net:switch:0"))
    with pytest.raises(a.Invalid):
        a.report(x, BUYER, cid, "proof")
    await feed(cb_update(ADMIN, "net:switch:1"))
    sid = a.report(x, BUYER, cid, "proof")
    net.configure(x.db, bid, REFERRER, "leave")
    assert a.change(x, OWNER, cid, "close") == 1000
    a.decide(x, ADMIN, sid, False, "invalid")
    assert ctx.db.user(OWNER)["balance"] == 5000
    assert not x.db.scalar("SELECT count(*) FROM exchange_fees")


async def test_payment_rollback_race(env):
    ctx, _, _ = env
    x, bid = await prepare(env)
    cid = launch(x, qty=1)
    net.activate(x.db, BUYER, net.distribute(x.db, bid, BUYER)[0]["ticket"])
    sid = a.report(x, BUYER, cid, "ok")
    x.db.exec("CREATE TRIGGER fail BEFORE INSERT ON exchange_fees BEGIN SELECT RAISE(ABORT,'rollback'); END")
    with pytest.raises(sqlite3.IntegrityError):
        a.decide(x, OWNER, sid, True)
    assert ctx.db.user(REFERRER)["balance"] == ctx.db.user(BUYER)["balance"] == 0
    assert not ctx.db.scalar("SELECT paid FROM net_sources")
    x.db.exec("DROP TRIGGER fail")
    stores = [DB(ctx.db.path) for _ in range(5)]

    def pay(db):
        try:
            a.decide(Exchange(replace(ctx, db=db)), OWNER, sid, True)
            return 1
        except a.Invalid:
            return 0

    try:
        with ThreadPoolExecutor(5) as pool:
            assert sum(pool.map(pay, stores)) == 1
    finally:
        for db in stores:
            db.close()
    assert ctx.db.user(REFERRER)["balance"] == 200
    assert ctx.db.scalar("SELECT sum(amount) FROM exchange_fees") == 50


async def test_rotation(env):
    x, bid = await prepare(env)
    for i in range(5):
        launch(x, str(i), 1)
    first = net.distribute(x.db, bid, BUYER)
    assert len(first) == 3 and net.distribute(x.db, bid, BUYER) == first
    net.distribute(x.db, bid, 88)
    assert x.db.scalar("SELECT min(offers) FROM net_orders") == 1


async def test_real_network_transport(env):
    """Use isolated database and socket on a deployment host, without contacting Telegram."""
    import socket
    import tempfile
    from pathlib import Path

    try:
        with socket.socket(socket.AF_UNIX):
            pass
    except PermissionError:
        pytest.skip("Unix sockets forbidden in this test environment")
    ctx, _, _ = env
    x, bid = await prepare(env)
    launch(x)
    with tempfile.TemporaryDirectory(prefix="net20-") as directory:
        cfg = replace(ctx.cfg, data_dir=Path(directory))
        runner = await sponsor_tasks.start_proxy(cfg, ctx.db)
        try:
            token = net.site(x.db, bid, REFERRER)["secret"]
            client = SponsorProxy(str(sponsor_tasks.sock_path(cfg)), token)
            try:
                status, body, error = await client.post("network", "/offers", {"uid": BUYER})
                assert status == 200 and error is None
                assert len(body["offers"]) == 1
                assert net.activate(x.db, BUYER, body["offers"][0]["ticket"]) == 1
            finally:
                await client.close()
        finally:
            await sponsor_tasks.stop_proxy(runner, cfg)
