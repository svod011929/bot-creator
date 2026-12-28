import sqlite3

import pytest
from aiogram.methods import EditMessageText
from aiohttp.test_utils import TestServer

from child.__main__ import build_dispatcher
from child.core import ChildApp
from child.db import SCHEMA
from child.files import write_config
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, make
from tests.test_task_center_7a3 import Provider


def legacy(path):
    conn = sqlite3.connect(path / "bot.db")
    conn.executescript(SCHEMA.replace("balance INTEGER", "balance REAL")
                       .replace("clicks INTEGER NOT NULL", "clicks REAL").replace("amount INTEGER", "amount REAL"))
    conn.execute("INSERT INTO users(id,balance,clicks,created_at) VALUES(?,30.5,NULL,1)", (A,))
    conn.execute("INSERT INTO withdrawals(user_id,amount,created_at) VALUES(?,15,1)", (A,))
    conn.commit()
    conn.close()


async def test_real_affinity(tmp_path, bot):
    legacy(tmp_path)
    app, feed = make(tmp_path, "starbot", bot)
    db = app.db
    assert db.user(A)["balance"] == 3050 and db.scalar("SELECT typeof(balance) FROM users") == "real"
    await feed(cb_update(A, "rs:gift:🧸"))
    assert not db.scalar("SELECT token FROM rs_action")
    assert db.resolve_withdrawal(1, True)
    await feed(cb_update(A, "rs:gift:🧸"))
    token = db.scalar("SELECT token FROM rs_action")
    for _ in range(2):
        await feed(cb_update(A, f"rs:send:{token}"))
    assert db.user(A)["balance"] == 1550 and db.withdrawal(2)["amount"] == 1500
    assert db.withdrawal(1)["status"] == "paid"
    assert db.resolve_withdrawal(2, True)
    app.set("star_click_reward", 1)
    await feed(cb_update(A, "rs:click"))
    row = db.one("SELECT * FROM rs_action WHERE kind='click'")
    for _ in range(2):
        await feed(cb_update(A, f"rs:tap:{row['token']}:{row['value'][0]}"))
    assert db.user(A)["balance"] == 1650 and db.user(A)["clicks"] == 1
    await feed(msg_update(A, "/withdraw"))
    await feed(msg_update(A, "15"))
    await feed(msg_update(A, "@tester"))
    assert db.user(A)["balance"] == 150
    db.resolve_withdrawal(3, False)
    db.resolve_withdrawal(3, False)
    assert db.user(A)["balance"] == 1650
    db.conn.close()
    reopened = ChildApp(tmp_path)
    assert reopened.db.user(A)["balance"] == 1650
    assert not reopened.db.try_spend(A, 1651)
    assert reopened.db.try_upgrade(A, level=1, cost=150, max_level=2)
    assert reopened.db.user(A)["balance"] == 1500
    reopened.db.exec("UPDATE users SET balance=1500.5")
    with pytest.raises(ValueError):
        reopened.db.add_balance(A,100)
    assert reopened.db.user(A)["balance"] == 1500.5


async def test_preview_and_real_user(tmp_path, bot, session):
    legacy(tmp_path)
    api = Provider()
    async with TestServer(api.app()) as server:
        write_config(tmp_path, dict(token="42:TEST",template="starbot",owner_id=OWNER,username="kid_bot",
                                    tgrass_key="fixture",tgrass_tasks_available=True,
                                    tgrass_base_url=str(server.make_url("")).rstrip("/")))
        app = ChildApp(tmp_path)
        dp = build_dispatcher(app)
        app.set("tgrass_task_reward",0.3)
        app.set("tgrass_task_budget",100)
        app.db.upsert_user(OWNER,None,"Owner",None)
        try:
            for uid in (OWNER,A):
                assert any(b.callback_data == "tc:open" for row in app.menu(uid).inline_keyboard for b in row)
                app.sponsor_router._save(uid,"tgrass",passed=app.sponsor_router.clock()+600)
                await dp.feed_update(bot,cb_update(uid,"tc:open"))
                buttons = session.of(EditMessageText)[-1].reply_markup.inline_keyboard
                assert any(b.url == "https://t.me/channel1" for row in buttons for b in row)
                assert app.task_center.spent() == (0 if uid == OWNER else 30)
            for _ in range(2):
                await dp.feed_update(bot,cb_update(A,"tc:check:1"))
            assert app.db.user(A)["balance"] == 3080
            assert app.db.user(OWNER)["balance"] == 0
        finally:
            await app.close_gates()
