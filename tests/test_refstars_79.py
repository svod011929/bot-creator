from child import refstars
from child.core import ChildApp
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B, make


async def setup(tmp_path, bot):
    app, feed = make(tmp_path, "starbot", bot)
    for uid in (OWNER, A, B):
        await feed(msg_update(uid, "/start"))
    return app, feed


async def test_promos(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    await feed(cb_update(A, "rs:create"))
    await feed(msg_update(A, "BAD 20 1"))
    assert not app.db.scalar("SELECT COUNT(*) FROM rs_codes")
    await feed(cb_update(OWNER, "rs:create"))
    await feed(msg_update(OWNER, "START 1,25 2"))
    await feed(cb_update(A, "rs:promo"))
    await feed(msg_update(A, "start"))
    await feed(msg_update(A, "/promo START"))
    assert app.db.user(A)["balance"] == 125
    assert app.db.scalar("SELECT remaining FROM rs_codes") == 1
    await feed(cb_update(OWNER, "rs:off:START:0"))
    await feed(msg_update(B, "/promo START"))
    assert app.db.user(B)["balance"] == 0


async def test_gift(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    db.add_balance(A, 5000)
    await feed(cb_update(A, "rs:gifts"))
    await feed(cb_update(A, "rs:gift:🧸"))
    data = "rs:send:" + db.scalar("SELECT token FROM rs_action")
    await feed(cb_update(B, data))
    assert db.user(A)["balance"] == 5000
    await feed(cb_update(A, data))
    await feed(cb_update(A, data))
    assert db.user(A)["balance"] == 3500
    reopened = ChildApp(tmp_path)
    assert reopened.db.withdrawal(1)["amount"] == 1500
    assert reopened.db.user(A)["balance"] == 3500
    db.resolve_withdrawal(1, False)
    db.resolve_withdrawal(1, False)
    assert db.user(A)["balance"] == 5000


async def test_click(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    await feed(cb_update(A, "rs:click"))
    assert not app.db.scalar("SELECT COUNT(*) FROM rs_action")
    app.set("star_click_reward", 0.1)
    await feed(cb_update(A, "rs:click"))
    row = app.db.one("SELECT * FROM rs_action")
    data = f"rs:tap:{row['token']}:{row['value'][0]}"
    await feed(cb_update(A, data))
    await feed(cb_update(A, data))
    assert app.db.user(A)["balance"] == 10


async def test_ranking(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    await feed(msg_update(555, f"/start r{A}"))
    for d in (1, 7, 30):
        await feed(cb_update(A, f"rs:top:{d}"))
        assert "Друзей · 1" in refstars.ranking(app.db, A, d)[0]
    app.db.exec("UPDATE users SET created_at=created_at-172800 WHERE id=555")
    assert "Друзей · 1" not in refstars.ranking(app.db, A, 1)[0]
    assert "Друзей · 1" in refstars.ranking(app.db, A, 7)[0]
