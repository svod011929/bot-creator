from concurrent.futures import ThreadPoolExecutor

import pytest
from aiogram.methods import SendMessage

from child import checks as g
from child.db import ChildDB
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B, make

CODE = "x" * 24


@pytest.fixture
def db(tmp_path):
    d = ChildDB(tmp_path / "bot.db")
    g.setup(d)
    d._set_meta("gifts:enabled", "1")
    for uid in range(1, 21):
        d.upsert_user(uid, None, "test", None)
    d.add_balance(A, 1000)
    yield d
    d.conn.close()


def test_personal(db):
    for _ in range(2):
        gift = g.issue(db, A, 420, 1, B, CODE)
    assert db.user(A)["balance"] == 580
    for uid in (A, 3):
        with pytest.raises(g.Invalid):
            g.claim(db, uid, CODE)
    with pytest.raises(g.Invalid):
        g.cancel(db, B, gift["id"])
    assert g.claim(db, B, CODE) == 420
    with pytest.raises(g.Invalid):
        g.claim(db, B, CODE)
    with pytest.raises(g.Invalid):
        g.cancel(db, A, gift["id"])
    assert db.user(B)["balance"] == 420


def test_multi(db):
    gift = g.issue(db, A, 200, 5, None, CODE)
    with pytest.raises(g.Invalid):
        g.issue(db, A, 1, 1, None, "y" * 24)
    g.claim(db, B, CODE)
    for uid in (A, B):
        with pytest.raises(g.Invalid):
            g.claim(db, uid, CODE)
    db._set_meta("gifts:enabled", "0")
    with pytest.raises(g.Invalid):
        g.claim(db, 3, CODE)
    assert g.cancel(db, A, gift["id"]) == 800
    db._set_meta("gifts:enabled", "1")
    with pytest.raises(g.Invalid):
        g.cancel(db, A, gift["id"])
    with pytest.raises(g.Invalid):
        g.claim(db, 4, CODE)
    assert db.user(A)["balance"] == 800


@pytest.mark.parametrize("text", ["0 3", "1.001 5", "-1 1", "1 1001", "inf 2", "1 0", "1e4 2"])
def test_invalid(text):
    with pytest.raises(g.Invalid):
        g.parse(text, False)


@pytest.mark.parametrize("refund", [True, False])
def test_race(db, tmp_path, refund):
    gift = g.issue(db, A, 1000, 1, None, CODE)

    def take(uid):
        conn = ChildDB.open_existing(tmp_path / "bot.db", writable=True)
        try:
            if uid == 1 and refund:
                return g.cancel(conn, A, gift["id"])
            return g.claim(conn, uid, CODE)
        except g.Invalid:
            return 0
        finally:
            conn.conn.close()

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(take, range(1, 10))) == 1000
    assert db.scalar("SELECT SUM(balance) FROM users") == 1000


@pytest.mark.parametrize("template", sorted(g.SUPPORTED))
@pytest.mark.parametrize("personal", [True, False])
async def test_dispatch(tmp_path, bot, session, template, personal):
    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(A, "/start"))
    await feed(cb_update(A, "gc:on"))
    assert not g.enabled(app.db)
    await feed(cb_update(OWNER, "gc:on"))
    assert g.enabled(app.db)
    app.db.add_balance(A, 1000)
    await feed(msg_update(A, "/checks"))
    await feed(cb_update(A, "gc:one" if personal else "gc:many"))
    await feed(msg_update(A, "2,50 20" if personal else "2,50 3"))
    button = session.of(SendMessage)[-1].reply_markup.inline_keyboard[0][0]
    assert button.callback_data.startswith("gc:issue:")
    await feed(cb_update(A, button.callback_data))
    code = button.callback_data.split(":")[-1]
    assert "https://t.me/kid_bot?start=gift_" + code in session.texts()[-1]
    await feed(cb_update(A, button.callback_data))
    assert app.db.user(A)["balance"] == (750 if personal else 250)
    await feed(msg_update(B, "/start gift_" + code))
    assert "Подарок" in session.texts()[-1]
    before = app.db.user(B)["balance"]
    await feed(cb_update(B, "gc:claim:" + code))
    await feed(cb_update(B, "gc:claim:" + code))
    assert app.db.user(B)["balance"] == before + 250
    await feed(cb_update(B, "gc:got:0"))
    assert "2.5" in session.texts()[-1].replace(",", ".")
    await feed(cb_update(A, "gc:sent:0"))
    await feed(cb_update(A, "gc:show:1"))
    await feed(cb_update(A, "gc:cancel:1"))
    assert app.db.user(A)["balance"] == 750
