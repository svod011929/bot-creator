from concurrent.futures import ThreadPoolExecutor

import pytest
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import Update, User

from child import star_withdrawals as stars
from child.db import ChildDB
from tests.conftest import cb_update, msg_update, user
from tests.test_child_bots import OWNER, A, B, make
from tests.test_refstars_79 import setup


async def test_username_and_shared_limit(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    db.add_balance(A, 6000)
    anonymous = {**user(A), "username": None}
    await feed(msg_update(A, "/withdraw", **{"from": anonymous}))
    assert "username" in session.texts()[-1]
    await feed(msg_update(A, "/withdraw"))
    await feed(msg_update(A, "15"))
    await feed(msg_update(A, "@fake", **{"from": anonymous}))
    assert db.user(A)["balance"] == 6000 and not db.withdrawal(1)
    await feed(cb_update(A, "rs:gift:🧸"))
    data = "rs:send:" + db.scalar("SELECT token FROM rs_action WHERE kind='gift'")
    update = cb_update(A, data).model_dump(by_alias=True)
    update["callback_query"]["from"]["username"] = None
    await feed(Update.model_validate(update))
    assert not db.withdrawal(1)
    await feed(cb_update(A, data))
    link = f'<a href="https://t.me/u{A}">@u{A}</a>'
    assert any(link in m.text for m in session.of(SendMessage) if m.chat_id == OWNER)
    await feed(msg_update(A, "/withdraw"))
    assert "ожидает" in session.texts()[-1]
    assert db.user(A)["balance"] == 4500
    db.exec("UPDATE users SET username='changed' WHERE id=?", A)
    for data in ("adm:wd", "wh:detail:pending:0:1"):
        await feed(cb_update(OWNER, data))
        assert link in session.texts()[-1]
    await feed(cb_update(OWNER, "wd:ok:1"))
    for text in ("/withdraw", "15", "реквизиты"):
        await feed(msg_update(A, text))
    assert link in session.texts()[-1]
    await feed(cb_update(A, "rs:gift:🧸"))
    assert db.user(A)["balance"] == 3000 and not db.withdrawal(3)
    assert not db.scalar("SELECT token FROM rs_action WHERE kind='gift'")


async def test_return_all(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    for uid in (A, A, B):
        db.add_balance(uid, 1500)
        db.create_withdrawal(uid, 1500, "", currency="⭐")

    async def confirm_button():
        await feed(cb_update(OWNER, "wh:refund"))
        return session.of(EditMessageText)[-1].reply_markup.inline_keyboard[0][0].callback_data

    stale = await confirm_button()
    db.resolve_withdrawal(1, True)
    await feed(cb_update(OWNER, stale))
    assert db.user(A)["balance"] == 0
    confirm = await confirm_button()
    await feed(cb_update(B, confirm))
    assert db.user(B)["balance"] == 0
    session.clear()
    await feed(cb_update(OWNER, confirm))
    await feed(cb_update(OWNER, confirm))
    assert db.withdrawal(1)["status"] == "paid"
    for uid in (A, B):
        assert db.user(uid)["balance"] == 1500
        assert len([m for m in session.of(SendMessage) if m.chat_id == uid and "ещё раз" in m.text]) == 1
    assert stars.submit(db, User.model_validate(user(A)), 1500, "", "⭐") == 4


async def test_concurrent_submission(tmp_path, bot):
    app, _ = make(tmp_path, "starbot", bot)
    db = app.db
    db.upsert_user(A, "tester", "Tester", None)
    db.add_balance(A, 5000)
    other = ChildDB(tmp_path / "bot.db")

    def send(conn):
        try:
            return stars.submit(conn, User.model_validate(user(A)), 1500, "", "⭐")
        except ValueError as exc:
            assert "ожидает" in str(exc)
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, [db, other])) == [0, 1]
    other.conn.close()
    assert db.user(A)["balance"] == 3500


async def test_atomic_refund(tmp_path, bot):
    app, _ = await setup(tmp_path, bot)
    db = app.db
    for uid in (A, B):
        db.add_balance(uid, 1500)
        db.create_withdrawal(uid, 1500, "", currency="⭐")
    db.exec("DELETE FROM users WHERE id=?", B)
    with pytest.raises(ValueError):
        stars.refund(db, stars.preview(db)[1])
    assert db.user(A)["balance"] == 0
    assert db.withdrawal(1)["status"] == "pending"
