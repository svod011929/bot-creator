import time

import pytest
from aiogram.methods import SendMessage
from aiohttp.test_utils import TestServer

from child.__main__ import build_dispatcher
from child.core import ChildApp
from child.files import write_config
from child.interface import FILE, apply, effective, key, load
from child.task_center import BUDGET_KEY, REWARD_KEY
from creator import autoplan as a
from creator.ui import btn, ikb
from tests.conftest import cb_update, msg_update
from tests.test_economics_ui import ADMIN, economic_env, last, paths  # noqa: F401
from tests.test_task_center_7a3 import Provider


@pytest.mark.parametrize("template", "microtasks refbot clicker digishop starbot gram".split())
async def test_combined(tmp_path, bot, session, template):
    async with TestServer(Provider().app()) as server:
        write_config(
            tmp_path,
            dict(
                token="42:TEST",
                template=template,
                owner_id=1,
                username="kid_bot",
                tgrass_key="fixture",
                tgrass_tasks_available=True,
                tgrass_base_url=str(server.make_url("")).rstrip("/"),
            ),
        )
        app = ChildApp(tmp_path)
        dp = build_dispatcher(app)
        try:
            app.set(REWARD_KEY, 0.25)
            app.set(BUDGET_KEY, 1)
            app.db.upsert_user(100, None, "U", None)
            app.sponsor_router._save(100, "tgrass", passed=app.sponsor_router.clock() + 600)
            if template == "microtasks":
                app.db.conn.execute("""INSERT INTO micro_tasks(title,reward,proof_types,approval_mode,repeat_mode,created_at)
                  VALUES('Local',10,'text','manual','once',1)""")
            else:
                app.db.conn.execute("INSERT INTO tasks(title,url,reward) VALUES('Local','https://example.org',10)")
            app.db.conn.commit()
            assert sum(b.callback_data == "tc:open" for row in app.menu(100).inline_keyboard for b in row) == 1
            await dp.feed_update(bot, cb_update(100, "tc:open"))
            assert "tc:check:1" in paths(session)
            assert "Local" in str(last(session))
            for _ in range(2):
                await dp.feed_update(bot, cb_update(100, "tc:check:1"))
            assert app.db.scalar("SELECT COUNT(*) FROM tgrass_done") == 1
            assert app.db.user(100)["balance"] == (0 if template == "gram" else 25)
        finally:
            await app.close_gates()
            app.db.conn.close()
            await dp.storage.close()


async def test_finance(economic_env):  # noqa: F811
    ctx, feed, session, _ = economic_env
    await feed(cb_update(ADMIN, "eco:setup"))
    await feed(msg_update(ADMIN, "3000 25"))
    assert "eco:ledger" in paths(session)
    assert a.hosting(300000, 2500, 70) == 1334
    db = ctx.db
    ts = int(time.time())
    start, end = a.period(ts)
    db.conn.execute(
        "INSERT INTO tgrass_ops(bot_id,tg_user_id,offer_id,owner_id,reward_kop,created_at) VALUES(1,2,3,4,50,?)", (start,)
    )
    db.conn.commit()

    def report():
        return a.network(db, "tgrass", "tgrass_ops", start, end, ts, 2500)

    assert report()["limit"] is None
    for t in range(start, end, a.DAY):
        for _ in range(2):
            a.store_day(db, "tgrass", 1, a.date_at(t), int(t == start), 1.2 if t == start else 0, ts)
    assert report()["limit"] == 90 and report()["net"] == 50
    await feed(cb_update(ADMIN, "eco:auto"))
    assert "0,90" in last(session).text or "0.9" in last(session).text
    await feed(cb_update(ADMIN, "eco:ledger"))
    assert "eco:auto" in paths(session)


@pytest.mark.parametrize("kind,source,value", [("b", "📋 Задания", "🔥"), ("t", "👤 Профиль", "Я & мой счёт")])
async def test_studio(economic_env, kind, source, value):  # noqa: F811
    ctx, feed, session, _ = economic_env
    for action in (kind, "scope", "s:starbot", "e:" + key(kind, source)):
        await feed(cb_update(ADMIN, "ux:" + action))
    await feed(msg_update(ADMIN, value))
    save = next(x for x in paths(session) if x.startswith("ux:save"))
    path = ctx.cfg.data_dir / FILE
    assert not path.exists()
    await feed(cb_update(ADMIN, save))
    doc = load(path)
    assert doc["rev"] == 1 and not effective(doc, "creator")
    method = SendMessage(chat_id=1, text="<b>👤 Профиль</b>", reply_markup=ikb([btn("📋 Задания", "tc:open")]))
    result = apply(method, effective(doc, "id1", "starbot"))
    item = result.reply_markup.inline_keyboard[0][0]
    assert item.callback_data == "tc:open"
    assert item.text == "🔥 Задания" if kind == "b" else result.text == "<b>Я &amp; мой счёт</b>"
    await feed(cb_update(ADMIN, "ux:history"))
    await feed(cb_update(ADMIN, next(x for x in paths(session) if x.startswith("ux:undo"))))
    await feed(cb_update(ADMIN, next(x for x in paths(session) if x.startswith("ux:save"))))
    assert not effective(load(path), "id1", "starbot")


async def test_hub_sync(economic_env):  # noqa: F811
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tests.test_design_ui import add_bot

    ctx, _, _, _ = economic_env
    db = ctx.db
    bid, _ = add_bot(ctx, uid=100)
    db.tgrass_apply(bid, 100, 100, "relay")
    db.tgrass_set(bid, status="approved", api_key="fixture")
    ts = int(time.time())
    start, end = a.period(ts)
    data = [
        dict(date=a.date_at(t), subs_count=int(t == start), income=1.5 if t == start else 0) for t in range(start, end, a.DAY)
    ]
    client = SimpleNamespace(statistics_range=AsyncMock(return_value=data))
    ctx.tgrass = SimpleNamespace(client=client)
    await a.sync(ctx, ts, 0)
    assert db.scalar("SELECT COUNT(*) FROM eco_network") == 7

    def check():
        return a.network(db, "tgrass", "tgrass_ops", start, end, ts, 2000)

    assert check()["limit"] is None
    with db.tx() as c:
        c.execute(
            "INSERT INTO tgrass_ops(bot_id,tg_user_id,offer_id,owner_id,reward_kop,created_at) VALUES(?,2,3,100,45,?)",
            (bid, start),
        )
    assert check()["limit"] == 120
    db.update_bot(bid, desired=1, next_charge_at=ts, hosting_balance=1000)
    db.charge_due_bots(450, ts)
    db.charge_due_bots(450, ts)
    assert db.scalar("SELECT SUM(amount) FROM eco_host") == 450
    assert ctx.expected_amount(100, "topup:9999")[0] is None
    assert ctx.expected_amount(100, "topup:10000")[0] == 10000
