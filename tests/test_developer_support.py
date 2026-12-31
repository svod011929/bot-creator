# ruff: noqa: F811
import time

import pytest
from aiogram.methods import EditMessageText, SendMessage
from aiohttp.test_utils import TestClient, TestServer

from creator import staff_access
from creator import support_hub as hub
from creator import support_link as link
from creator.db import DB
from creator.handlers.admin import group_kb
from tests.conftest import cb_update
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401


async def test_roundtrip(env, bot, monkeypatch):
    ctx, feed, session = env
    db = DB(":memory:")
    hub.init(db)
    assert not await link.deliver(ctx, bot)
    assert not hub.enabled(ctx, link.HUB)
    assert "ds:home" in str(group_kb(ctx, ADMIN, "settings"))
    await feed(cb_update(OWNER, "ds:on"))
    await feed(cb_update(ADMIN, "dh:home"))
    assert not session.of(EditMessageText)
    await feed(cb_update(ADMIN, "ds:on"))
    confirm = session.of(EditMessageText)[-1].reply_markup.inline_keyboard[0][0].callback_data
    assert not link.consent(ctx, bot.id)
    async with TestClient(TestServer(hub.application(db))) as client:
        assert (await client.get("/health")).status == 200
        assert (await client.get("/v1/report")).status == 405
        assert (await client.post("/v1/report")).status == 401
        sent = []

        async def post(secret, payload):
            sent.append(payload)
            assert str(ADMIN) not in payload["name"]
            assert bot.token not in str(payload)
            res = await client.post("/v1/report", json=payload, headers={"Authorization": "Bearer " + secret})
            assert res.status == 200, await res.text()
            return True

        monkeypatch.setattr(link, "post", post)
        await feed(cb_update(ADMIN, confirm))
        assert link.consent(ctx, bot.id) and len(sent) == 1
        await feed(cb_update(ADMIN, confirm))
        assert len(sent) == 1
        row = db.one("SELECT * FROM support_nodes")
        assert row and row["username"] == ctx.bot_username and "sample" not in row["report"]
        assert ctx.bot_username in hub.card(db, row["id"], "all", 0)[0]
        assert "История" in hub.card(db, row["id"], "all", 0, True)[0]
        assert link.DEVELOPER not in ctx.cfg.admin_ids
        assert not ctx.staff_mask(link.DEVELOPER)
        now = int(time.time())
        await hub.notify(db, bot, now)
        assert session.of(SendMessage)[-1].chat_id == link.DEVELOPER
        hub.sweep(db, now + 901)
        assert db.scalar("SELECT state FROM support_nodes") == "lost"
        assert ctx.bot_username in str(hub.listing(db, "lost", 0))
        await feed(cb_update(ADMIN, "ds:off"))
        await feed(cb_update(ADMIN, session.of(EditMessageText)[-1].reply_markup.inline_keyboard[0][0].callback_data))
        assert not link.consent(ctx, bot.id)
        assert len(sent) == 2 and sent[-1]["body"].endswith(" forget")
        assert not db.scalar("SELECT COUNT(*) FROM support_nodes")
        assert not await link.deliver(ctx, bot)
    db.close()


async def test_access(env, bot, monkeypatch):
    ctx, _, _ = env
    monkeypatch.setenv("CREATOR_SUPPORT_OPT_IN", f"{bot.id}/{ADMIN}")
    link.bootstrap(ctx, bot.id)
    assert link.consent(ctx, bot.id)
    ctx.db.upsert_user(link.DEVELOPER, "tech", "Developer")
    with pytest.raises(PermissionError):
        link.change(ctx, bot.id, OWNER, "grant")
    link.change(ctx, bot.id, ADMIN, "grant")
    assert ctx.staff_mask(link.DEVELOPER) == staff_access.OPERATIONS
    assert not ctx.is_admin(link.DEVELOPER)
    assert not staff_access.effective_mask(ctx.db, ctx.cfg, link.DEVELOPER, ts=int(time.time()) + 3601)
    link.change(ctx, bot.id, ADMIN, "revoke")
    assert not ctx.staff_mask(link.DEVELOPER)
    link.change(ctx, bot.id, ADMIN, "grant")
    link.change(ctx, bot.id, ADMIN, "off")
    link.bootstrap(ctx, bot.id)
    assert not ctx.staff_mask(link.DEVELOPER)
    assert not link.consent(ctx, bot.id)


async def test_offline(env, bot, monkeypatch):
    ctx, _, _ = env
    link.change(ctx, bot.id, ADMIN, "on")

    async def broken(*a):
        raise TimeoutError

    monkeypatch.setattr(link, "post", broken)
    assert not await link.deliver(ctx, bot)
    assert link.number(ctx.db, "error")
    link.change(ctx, bot.id, ADMIN, "off")
    assert not await link.deliver(ctx, bot)
    assert not link.consent(ctx, bot.id)
    assert link.number(ctx.db, "forget") == bot.id


@pytest.mark.parametrize("changes", [{"codes": ["anything"]}, {"v": "<html>"}, {"live": -1}, {"x": "bad"}, {"queue": True}])
async def test_reject(env, changes):
    report = link.snapshot(env[0])
    report.update(changes)
    assert link.decode(link.PREFIX + "a" * 24 + " " + link.encode(report)) is None


async def test_hub(env, bot):
    ctx, _, _ = env
    ctx.cfg.admin_ids.add(link.DEVELOPER)
    assert not hub.enabled(ctx, bot.id)
    assert hub.enabled(ctx, link.HUB)
    hub.init(ctx.db)
    r = await hub.listen(ctx.db)
    await r.cleanup()


async def test_secret_isolation_and_replay(env):
    ctx, _, _ = env
    db = ctx.db
    hub.init(db)
    body = link.PREFIX + "b" * 24 + " " + link.encode(link.snapshot(ctx))
    payload = {"name": "TestBot", "seq": time.time_ns() // 1000, "body": body}
    async with TestClient(TestServer(hub.application(db))) as client:

        async def send(key):
            return (await client.post("/v1/report", json=payload, headers={"Authorization": "Bearer " + key * 64})).status

        assert await send("a") == 200
        assert await send("a") == 409
        assert await send("c") == 200
        payload.update(seq=payload["seq"] + 1, body=link.PREFIX + "a" * 24 + " forget")
        assert await send("c") == 200
        assert db.scalar("SELECT COUNT(*) FROM support_nodes") == 1
        payload.update(seq=payload["seq"] + 1, body=body)
        assert await send("c") == 409
        payload["name"] = "<bad>bot"
        assert await send("b") == 400
        hub.sweep(db, int(time.time()) + hub.RETENTION + 1)
        assert not db.scalar("SELECT COUNT(*) FROM support_nodes")


async def test_real_hub_routes(env, session):
    from aiogram import Bot

    from creator.app import build_dispatcher
    from tests.conftest import msg_update

    ctx, _, _ = env
    ctx.cfg.admin_ids.add(link.DEVELOPER)
    hub.init(ctx.db)
    dp = build_dispatcher(ctx)
    fake = Bot(f"{link.HUB}:fixture", session=session)
    await dp.feed_update(fake, msg_update(link.DEVELOPER, "/developer"))
    assert "Кабинет разработчика" in session.of(SendMessage)[-1].text
    await dp.feed_update(fake, cb_update(ADMIN, "dh:all:0"))
    assert not session.of(EditMessageText)
    await dp.feed_update(fake, cb_update(link.DEVELOPER, "dh:all:0"))
    assert "Выберите Креатор" in session.of(EditMessageText)[-1].text


@pytest.mark.parametrize("answer", ["", "нет", "no", "ok", "да", "YES"])
async def test_update_prompt(env, bot, answer):
    ctx, _, _ = env
    ctx.cfg.bot_token = bot.token
    db = ctx.db
    link.offer_update(ctx.cfg, db.conn, lambda _: answer)
    assert link.consent(ctx, bot.id) == (answer in ("да", "YES"))
    assert not ctx.staff_mask(link.DEVELOPER)
    assert link.DEVELOPER not in ctx.cfg.admin_ids
    if link.consent(ctx, bot.id):
        key = db.kv_get(link.KEY + "secret")
        link.offer_update(ctx.cfg, db.conn, lambda _: pytest.fail("already connected"))
        assert key and key == db.kv_get(link.KEY + "secret")
        link.change(ctx, bot.id, ADMIN, "off")
        link.offer_update(ctx.cfg, db.conn, lambda _: pytest.fail("pending deletion"))


async def test_dashboard_is_private_to_one_user_and_bot(env, bot, session):
    from tests.conftest import msg_update

    ctx, feed, _ = env
    ctx.cfg.bot_token = bot.token
    ctx.cfg.admin_ids.add(link.DEVELOPER)
    await feed(msg_update(link.DEVELOPER, "/developer"))
    await feed(cb_update(link.DEVELOPER, "dh:home"))
    assert not session.of(EditMessageText)
    assert not any("Кабинет разработчика" in m.text for m in session.of(SendMessage))
    assert "dh:home" not in str(group_kb(ctx, link.DEVELOPER, "settings"))
    ctx.cfg.bot_token = f"{link.HUB}:fixture"
    ctx.cfg.admin_ids = {link.DEVELOPER}
    link.offer_update(ctx.cfg, ctx.db.conn, lambda _: pytest.fail("hub"))


async def test_update_prompt_race(env, bot):
    ctx, _, _ = env
    ctx.cfg.bot_token = bot.token

    def change_during_prompt(_):
        link.change(ctx, bot.id, ADMIN, "on")
        link.change(ctx, bot.id, ADMIN, "off")
        return "да"

    link.offer_update(ctx.cfg, ctx.db.conn, change_during_prompt)
    assert not link.consent(ctx, bot.id)
