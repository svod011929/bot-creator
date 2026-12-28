from concurrent.futures import ThreadPoolExecutor

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto

from child import refstars
from child import rs27 as svc
from child import rs27_support as tickets
from child.core import ChildApp
from child.files import write_config
from tests.conftest import cb_update, msg_update
from tests.test_refstars_79 import OWNER, A, B, setup


async def configure(feed, field, value):
    await feed(cb_update(OWNER, "r7:" + field))
    await feed(msg_update(OWNER, value))


async def test_milestones_bonus(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    await feed(msg_update(91, f"/start r{A}"))
    assert not svc.progress(db, A) and db.user(91)["balance"] == 0
    await configure(feed, "bonus", "0,75")
    await configure(feed, "step", "2")
    await feed(msg_update(91, "/start"))
    assert db.user(91)["balance"] == 0
    for _ in range(2):
        await feed(msg_update(92, f"/start r{A}"))
    assert db.user(92)["balance"] == 75
    assert "1 из 2" in svc.progress(db, A)
    await configure(feed, "step", "1")
    await feed(msg_update(93, f"/start r{A}"))
    assert db.user(A)["balance"] == 300
    assert db.scalar("select count(*) from rs27_wins") == 1
    await feed(cb_update(A, "r7:take:1"))
    assert "Запас" in session.of(AnswerCallbackQuery)[-1].text
    await configure(feed, "links", "https://t.me/test?start=one\nhttps://t.me/test?start=two")
    await feed(cb_update(B, "r7:take:1"))
    assert svc.stock(db) == 2
    for _ in range(2):
        await feed(cb_update(A, "r7:take:1"))
        assert session.of(EditMessageText)[-1].reply_markup.inline_keyboard[0][0].url.endswith("=one")
    assert svc.stock(db) == 1
    with pytest.raises(ValueError):
        svc.load_links(db, "https://t.me/aaanew\nhttps://t.me/test?start=one")
    assert svc.stock(db) == 1
    await feed(msg_update(94, f"/start r{A}"))
    db.conn.close()
    again = ChildApp(tmp_path)
    assert svc.claim(again.db, A, 2).endswith("=two")
    assert svc.claim(again.db, A, 1).endswith("=one")
    assert again.db.user(A)["balance"] == 400
    again.db.conn.close()


async def test_delayed_bonus(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    app.set("required_channel", "@testchannel")
    app.set("channel_url", "https://t.me/testchannel")
    app.db.exec("UPDATE rs27_config SET bonus=25")
    session.member_status = "left"
    await feed(msg_update(99, "/start"))
    assert app.db.user(99)["balance"] == 0
    app.db.exec("UPDATE rs27_config SET bonus=333")
    session.member_status = "member"
    await feed(cb_update(99, "chk_sub"))
    await feed(msg_update(99, "/start"))
    assert app.db.user(99)["balance"] == 25
    app.db.conn.close()


async def test_promos(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    await configure(feed, "code", f"PER 2,50 1 24 1 {A}")
    assert "start=promo_PER" in session.of(SendMessage)[-1].text
    for uid in (A, B):
        await feed(msg_update(uid, "/start promo_PER"))
        assert db.user(uid)["balance"] == 0
    await feed(msg_update(93, f"/start r{A}"))
    await feed(cb_update(OWNER, "r7:pause:PER:1"))
    await feed(msg_update(A, "/promo PER"))
    assert db.user(A)["balance"] == 100
    await feed(cb_update(OWNER, "r7:pause:PER:0"))
    await feed(msg_update(A, "/start promo_per"))
    await feed(msg_update(A, "/promo PER"))
    assert db.user(A)["balance"] == 350 and svc.promo(db, "PER")["used"] == 1
    svc.new_code(db, "OLD 1 2 1")
    db.exec("UPDATE rs27_promos SET expires=1 WHERE code='OLD'")
    with pytest.raises(ValueError):
        refstars.redeem(db, B, "OLD")
    await configure(feed, "code", "NEW 1 4")
    await feed(msg_update(B, "/promo NEW"))
    await feed(msg_update(B, "/start promo_NEW"))
    assert db.user(B)["balance"] == 100
    db.conn.close()


async def test_ticket_flow(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    await feed(msg_update(A, "/support"))
    assert "Мои обращения" in session.of(SendMessage)[-1].text
    await feed(cb_update(A, "r7:reply:mine:0"))
    await feed(msg_update(A, "Мой <номер>"))
    assert "&lt;номер&gt;" in session.of(SendMessage)[-1].text
    assert session.of(SendMessage)[-2].chat_id == OWNER
    await feed(cb_update(OWNER, "r7:box:wait:0"))
    await feed(cb_update(OWNER, "r7:thread:open:1:0"))
    assert "Мой" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, "r7:reply:open:1"))
    await feed(msg_update(OWNER, "Ответ"))
    assert db.scalar("select unread from rs27_tickets") == 1
    for route in ["r7:thread:mine:1:0", "r7:thread:open:1:0", "r7:close:mine:1", "r7:settings", "r7:bonus", "r7:codes:0"]:
        count = len(session.of(EditMessageText))
        await feed(cb_update(B, route))
        assert len(session.of(EditMessageText)) == count
    await feed(cb_update(A, "r7:thread:mine:1:0"))
    assert db.scalar("select unread from rs27_tickets") == 0
    await feed(cb_update(A, "r7:reply:mine:1"))
    await feed(msg_update(A, photo=[dict(file_id="file", file_unique_id="uniq", width=100, height=100)], caption="Снимок"))
    await feed(cb_update(B, "r7:photo:mine:1:3"))
    assert not session.of(SendPhoto)
    await feed(cb_update(OWNER, "r7:photo:wait:1:3"))
    assert session.of(SendPhoto)[-1].photo == "file"
    await feed(cb_update(A, "r7:thread:mine:1:1"))
    assert "Мой" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, "r7:close:open:1"))
    assert db.scalar("select closed from rs27_tickets") == 1
    await feed(cb_update(A, "r7:reopen:mine:1"))
    assert db.scalar("select closed from rs27_tickets") == 0
    with pytest.raises(ValueError):
        tickets.send(app, A, "mine", 0, "two", None, 123)
    await feed(cb_update(OWNER, "r7:reply:open:1"))
    write_config(tmp_path, {**app.cfg, "owner_id": B})
    await feed(msg_update(OWNER, "secret"))
    assert db.scalar("select count(*) from rs27_messages") == 3
    db.conn.close()


async def test_races(tmp_path, bot):
    app, _ = await setup(tmp_path, bot)
    db = app.db
    svc.new_code(db, "RACE 1 1")

    def run(uid):
        try:
            return refstars.redeem(db, uid, "RACE")
        except ValueError:
            return 0

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(run, [A, B, A, B])) == 100
        svc.load_links(db, "https://t.me/test?start=one")
        db.exec("insert into rs27_wins(uid,friend,earned) values(10,55,0),(20,56,0)")

        def take(pair):
            try:
                return bool(svc.claim(db, *pair))
            except ValueError:
                return False

        assert sum(pool.map(take, [(A, 1), (B, 2)])) == 1
    db.conn.close()
