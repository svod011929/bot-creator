import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from aiogram.methods import SendMessage

from child import ads as a
from creator import withdrawals
from creator.db import DB
from creator.exchange import Exchange
from creator.finance_obligations import obligations
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, BUYER, OWNER, REFERRER
from tests.test_creator_flow import env as exchange_env

env = exchange_env


def draft(nonce="a", qty=2, **kw):
    d = dict(nonce=nonce, kind="other", url="", title="Тест", brief="текст", reward=1000, qty=qty, fee=50, proof="text")
    d.update(kw)
    return d


async def seed(env):
    ctx, feed, _ = env
    for uid in (OWNER, BUYER, ADMIN, REFERRER):
        await feed(msg_update(uid, "/start"))
    ctx.db.change_balance(OWNER, 5000, "topup")
    await feed(cb_update(ADMIN, "ad:open:1"))
    x = Exchange(ctx)
    assert a.enabled(x.db) and a.rate(x.db) == 5
    return x


@pytest.mark.parametrize("kind", list(a.KINDS))
async def test_ui(env, kind):
    ctx, feed, session = env
    x = await seed(env)

    async def click(uid, key):
        await feed(cb_update(uid, "ad:" + key))

    await feed(msg_update(OWNER, "/exchange"))
    assert "Рекламная биржа" in session.texts()[-1]
    await click(OWNER, "new")
    await click(OWNER, "kind:" + kind)
    link = "https://t.me/channel" + ("/123" if kind in ("post", "reaction") else "")
    for text in ("Мой заказ", link, "Условия"):
        await feed(msg_update(OWNER, text))
    if kind not in a.AUTO:
        await click(OWNER, "photo" if kind == "bot" else "text")
    await feed(msg_update(OWNER, "10 2"))
    request = session.of(SendMessage)[-1]
    data = request.reply_markup.inline_keyboard[0][0].callback_data
    assert data.startswith("ad:send:"), session.texts()[-3:]
    await feed(cb_update(OWNER, data))
    await feed(cb_update(OWNER, data))
    assert ctx.db.user(OWNER)["balance"] == 2900
    await click(OWNER, "accept:1")
    assert a.campaign(x.db, 1)["status"] == "review"
    await click(ADMIN, "mod:0")
    await click(ADMIN, "card:1")
    await click(ADMIN, "accept:1")
    if kind == "group":
        assert a.campaign(x.db, 1)["status"] == "review"
        await click(ADMIN, "reject:1")
        await feed(msg_update(ADMIN, "Нужна группа"))
        assert ctx.db.user(OWNER)["balance"] == 5000
        return
    await click(BUYER, "jobs:0")
    assert "Мой заказ" in session.texts()[-1]
    await click(BUYER, "list:" + kind + ":best:0")
    await click(BUYER, "save:1")
    assert len(x.browse(BUYER, "saved", "new", 0)) == 1
    await feed(msg_update(BUYER, "/start job_1"))
    await click(BUYER, "job:1")
    assert ctx.db.scalar("SELECT count(*) FROM exchange_visits") == 1
    session.member_status = "left"
    await click(BUYER, "work:1")
    if kind in a.AUTO:
        assert ctx.db.user(BUYER)["balance"] == 0
        session.member_status = "member"
        await click(BUYER, "work:1")
        await click(BUYER, "work:1")
    else:
        if kind == "bot":
            await feed(msg_update(BUYER, photo=[dict(file_id="file", file_unique_id="id", width=100, height=100)]))
        else:
            await feed(msg_update(BUYER, "Ответ"))
        await click(OWNER, "queue:0")
        await click(OWNER, "read:1")
        await click(OWNER, "pay:1")
        await click(OWNER, "pay:1")
    assert withdrawals.available(ctx.db, BUYER).available == 1000, session.texts()[-4:]
    assert ctx.db.scalar("SELECT SUM(amount) FROM exchange_fees") == 50
    assert ctx.db.user(ADMIN)["balance"] == 0
    assert not x.browse(BUYER, "all", "new", 0)
    await click(OWNER, "close:1")
    assert ctx.db.user(OWNER)["balance"] == 3950
    await click(BUYER, "history:0")
    assert "Оплачено" in session.texts()[-1]
    await click(ADMIN, "settings")
    assert "0,50 ₽" in session.texts()[-1]


@pytest.mark.parametrize("pay", [True, False])
async def test_arbitration(env, pay):
    ctx, feed, session = env
    x = await seed(env)
    cid = a.create(x.db, OWNER, draft())
    a.change(x, ADMIN, cid, "accept")
    sid = a.report(x, BUYER, cid, "текст")
    await feed(cb_update(OWNER, "ad:deny:1"))
    await feed(msg_update(OWNER, "Другая ссылка"))
    assert ctx.db.scalar("SELECT count(*) FROM exchange_cases") == 1
    for user in (BUYER, REFERRER, OWNER):
        with pytest.raises(a.Invalid):
            a.decide(x, user, sid, True)
    assert a.change(x, OWNER, cid, "close") == 1050
    assert obligations(ctx.db).exchange_reserve_kop == 1050
    await feed(cb_update(ADMIN, "ad:cases:0"))
    await feed(cb_update(ADMIN, "ad:read:1"))
    assert "Другая ссылка" in session.texts()[-1]
    if pay:
        await feed(cb_update(ADMIN, "ad:pay:1"))
    else:
        await feed(cb_update(ADMIN, "ad:deny:1"))
        await feed(msg_update(ADMIN, "Не соблюдены условия"))
    assert obligations(ctx.db).exchange_reserve_kop == 0
    assert ctx.db.user(OWNER)["balance"] == (3950 if pay else 5000)
    assert ctx.db.user(BUYER)["balance"] == (1000 if pay else 0)


async def test_reserve_does_not_create_withdrawable_funds(env):
    ctx, _, _ = env
    x = await seed(env)
    ctx.db.change_balance(OWNER, 1000, "ref")
    cid = a.create(x.db, OWNER, draft())
    assert withdrawals.available(ctx.db, OWNER).available == 0
    a.change(x, ADMIN, cid, "reject", "Причина")
    assert withdrawals.available(ctx.db, OWNER).available == 1000
    assert obligations(ctx.db).balance_reserve_indicator == 6000
    assert a.create(x.db, OWNER, draft()) == cid
    assert ctx.db.user(OWNER)["balance"] == 6000


async def test_admin_only(env):
    ctx, feed, _ = env
    await feed(cb_update(BUYER, "ad:open:1"))
    await feed(cb_update(ADMIN, "ad:open:1", chat={"id": -111, "type": "group"}))
    assert not a.enabled(Exchange(ctx).db)
    await feed(cb_update(ADMIN, "ad:open:1"))
    await feed(cb_update(BUYER, "ad:rate:20"))
    assert a.rate(Exchange(ctx).db) == 5


async def test_concurrent_payment(env):
    ctx, _, _ = env
    x = await seed(env)
    cid = a.create(x.db, OWNER, draft(qty=1))
    a.change(x, ADMIN, cid, "accept")
    sid = a.report(x, BUYER, cid, "ответ")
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
    assert ctx.db.scalar("SELECT count(*) FROM exchange_fees") == 1
    assert ctx.db.user(BUYER)["balance"] == 1000


async def test_rollback_and_new_rate(env):
    ctx, _, _ = env
    x = await seed(env)
    cid = a.create(x.db, OWNER, draft())
    a.configure(x, ADMIN, "rate", 20)
    with pytest.raises(a.Invalid):
        a.create(x.db, OWNER, draft("b"))
    a.change(x, ADMIN, cid, "accept")
    sid = a.report(x, BUYER, cid, "ok")
    ctx.db.conn.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON exchange_fees
                            BEGIN SELECT RAISE(ABORT,'forced failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        a.decide(x, OWNER, sid, True)
    assert ctx.db.user(BUYER)["balance"] == 0
    assert a.campaign(x.db, cid)["held"] == 1
    assert obligations(ctx.db).exchange_reserve_kop == 2100
    assert not ctx.db.scalar("SELECT count(*) FROM exchange_fees")
    ctx.db.conn.execute("DROP TRIGGER fail_insert")
    a.decide(x, OWNER, sid, True)
    assert ctx.db.scalar("SELECT sum(amount) FROM exchange_fees") == 50


async def test_late_worker_escalation(env):
    ctx, feed, session = env
    x = await seed(env)
    cid = a.create(x.db, OWNER, draft())
    a.change(x, ADMIN, cid, "accept")
    sid = a.report(x, BUYER, cid, "proof")
    with pytest.raises(a.Invalid):
        x.escalate(BUYER, sid)
    ctx.db.conn.execute("UPDATE ad_reports SET created=created-172801")
    with pytest.raises(a.Invalid):
        x.escalate(REFERRER, sid)
    await feed(cb_update(BUYER, "ad:history:0"))
    await feed(cb_update(BUYER, "ad:escalate:1"))
    assert "передан в арбитраж" in session.texts()[-1]
    with pytest.raises(a.Invalid):
        x.escalate(BUYER, sid)
    await feed(cb_update(ADMIN, "ad:pay:1"))
    assert ctx.db.user(BUYER)["balance"] == 1000
