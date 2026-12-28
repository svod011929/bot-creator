from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from aiogram.methods import SendMessage

from child import ads as a
from child.core import ChildApp
from child.db import ChildDB
from child.files import write_config
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B, make


@pytest.fixture
def app(tmp_path):
    write_config(tmp_path, {"token": "42:TEST", "owner_id": OWNER, "template": "microtasks", "username": "kid_bot"})
    x = ChildApp(tmp_path)
    for uid in range(1, 21):
        x.db.upsert_user(uid, None, "test", None)
    x.db.add_balance(A, 10000)
    a.configure(x, OWNER, "open", 1)
    a.configure(x, OWNER, "rate", 10)
    yield x
    x.db.conn.close()


def draft(**changes):
    return dict(
        dict(nonce="a", title="Тест", brief="Прислать текст", url="", proof="text", kind="other", reward=250, fee=25, qty=3),
        **changes,
    )


def check(app):
    db = app.db
    total = db.scalar("SELECT sum(balance) FROM users")
    reserve = db.scalar("SELECT coalesce(sum((qty-paid-returned)*(reward+fee)),0) FROM ad_campaigns")
    assert total + reserve == 10000
    for c in db.all("SELECT * FROM ad_campaigns"):
        assert c["held"] == db.scalar("SELECT count(*) FROM ad_reports WHERE status='pending' AND campaign=?", c["id"])


def test_lifecycle(app):
    db = app.db
    cid = a.create(db, A, draft())
    assert a.create(db, A, draft()) == cid and db.user(A)["balance"] == 9175
    with pytest.raises(a.Invalid):
        a.change(app, A, cid, "accept")
    with pytest.raises(a.Invalid):
        a.report(app, B, cid, "demo")
    a.change(app, OWNER, cid, "accept")
    with pytest.raises(a.Invalid):
        a.report(app, A, cid, "self")
    sid = a.report(app, B, cid, "proof")
    with pytest.raises(a.Invalid):
        a.report(app, B, cid, "again")
    with pytest.raises(a.Invalid):
        a.decide(app, 4, sid, True)
    with pytest.raises(a.Invalid):
        a.change(app, 3, cid, "close")
    a.change(app, A, cid, "pause")
    with pytest.raises(a.Invalid):
        a.report(app, 3, cid, "proof")
    a.change(app, A, cid, "resume")
    sid2 = a.report(app, 3, cid, "proof")
    a.configure(app, OWNER, "rate", 20)
    a.configure(app, OWNER, "open", 0)
    assert a.change(app, A, cid, "close") == 275
    check(app)
    a.decide(app, A, sid, True)
    a.decide(app, OWNER, sid2, False, "Нет ответа")
    assert db.user(A)["balance"] == 9725 and db.user(B)["balance"] == 250 and db.user(OWNER)["balance"] == 25
    with pytest.raises(a.Invalid):
        a.decide(app, A, sid, True)
    with pytest.raises(a.Invalid):
        a.change(app, OWNER, cid, "close")
    check(app)


@pytest.mark.parametrize(
    "changes",
    [
        dict(reward=0),
        dict(fee=0),
        dict(qty=10001),
        dict(qty=1000),
        dict(url="javascript:test"),
        dict(kind="bot"),
        dict(proof="auto"),
    ],
)
def test_bad_order(app, changes):
    with pytest.raises(a.Invalid):
        a.create(app.db, A, draft(**changes))
    assert app.db.user(A)["balance"] == 10000


def test_reject(app):
    cid = a.create(app.db, A, draft())
    assert a.change(app, OWNER, cid, "reject", "Исправьте описание") == 825
    with pytest.raises(a.Invalid):
        a.change(app, OWNER, cid, "reject", "Повтор")
    check(app)


def test_races(app, tmp_path):
    cid = a.create(app.db, A, draft(qty=1))
    a.change(app, OWNER, cid, "accept")

    def race(uid):
        db = ChildDB.open_existing(tmp_path / "bot.db", writable=True)
        other = SimpleNamespace(db=db, s=app.s, is_owner=app.is_owner, owner_id=OWNER)
        try:
            if uid < 20:
                return a.report(other, uid, cid, "xyz")
            a.decide(other, A, 1, True)
            return 1
        except a.Invalid:
            return 0
        finally:
            db.conn.close()

    with ThreadPoolExecutor(5) as pool:
        assert sum(pool.map(race, range(2, 10))) == 1
        assert sum(pool.map(race, range(20, 29))) == 1
    assert a.campaign(app.db, cid)["status"] == "done"
    check(app)


def test_retry_and_pending(app):
    app.set("max_pending", 1)
    cid = a.create(app.db, A, draft())
    cid2 = a.create(app.db, A, draft(nonce="b"))
    for n in (cid, cid2):
        a.change(app, OWNER, n, "accept")
    sid = a.report(app, B, cid, "test")
    with pytest.raises(a.Invalid):
        a.report(app, B, cid2, "second")
    a.decide(app, A, sid, False, "ошибка")
    a.report(app, B, cid, "исправлено")
    check(app)


@pytest.mark.parametrize("kind", list(a.KINDS))
async def test_ui(tmp_path, bot, session, kind):
    app, feed = make(tmp_path, "microtasks", bot)

    async def click(uid, action):
        await feed(cb_update(uid, "ad:" + action))

    for uid in (OWNER, A, B):
        await feed(msg_update(uid, "/start"))
    await click(A, "open:1")
    assert not a.enabled(app.db)
    await click(OWNER, "home")
    await click(OWNER, "settings")
    await click(OWNER, "open:1")
    await click(OWNER, "rate:5")
    app.db.add_balance(A, 1000)
    await feed(msg_update(A, "/ads"))
    assert "Кабинет" in session.texts()[-1]
    await click(A, "new")
    await click(A, "kind:" + kind)
    link = "https://t.me/channel" + ("/123" if kind in ("post", "reaction") else "")
    for text in ("Проверка", link, "Условия"):
        await feed(msg_update(A, text))
    if kind not in a.AUTO:
        await click(A, "photo" if kind == "bot" else "text")
    await feed(msg_update(A, "2 2"))
    request = session.of(SendMessage)[-1]
    data = request.reply_markup.inline_keyboard[0][0].callback_data
    assert data.startswith("ad:send:"), session.texts()[-2:]
    await feed(cb_update(A, data))
    await feed(cb_update(A, data))
    assert app.db.user(A)["balance"] == 580
    await click(OWNER, "mod:0")
    await click(OWNER, "card:1")
    await click(OWNER, "accept:1")
    if kind == "group":
        assert a.campaign(app.db, 1)["status"] == "review"
        await click(OWNER, "reject:1")
        await feed(msg_update(OWNER, "Нужна группа"))
        assert app.db.user(A)["balance"] == 1000
        return
    await click(B, "jobs:0")
    await click(B, "job:1")
    session.member_status = "left"
    await click(B, "work:1")
    if kind in a.AUTO:
        assert app.db.user(B)["balance"] == 0
        session.member_status = "member"
        await click(B, "work:1")
        await click(B, "work:1")
    else:
        if kind == "bot":
            await feed(msg_update(B, photo=[dict(file_id="file", file_unique_id="id", width=100, height=100)]))
        else:
            await feed(msg_update(B, "Ответ"))
        await click(A, "queue:0")
        await click(A, "read:1")
        await click(A, "pay:1")
        await click(A, "pay:1")
    assert app.db.user(B)["balance"] == 200, session.texts()[-4:]
    assert app.db.user(OWNER)["balance"] == 10
    await click(A, "close:1")
    assert app.db.user(A)["balance"] == 790
    await click(B, "history:0")
    assert "Оплачено" in session.texts()[-1]


def test_ledger(app):
    cid = a.create(app.db, A, draft())
    a.change(app, OWNER, cid, "accept")
    sid = a.report(app, B, cid, "proof")
    a.decide(app, A, sid, True)
    a.change(app, A, cid, "close")
    assert [tuple(x) for x in app.db.all("SELECT kind,amount FROM ad_events ORDER BY id")] == [
        ("reserve", 825),
        ("spent", 275),
        ("refund", 550),
    ]


def test_atomic_rollback(app):
    cid = a.create(app.db, A, draft())
    a.change(app, OWNER, cid, "accept")
    sid = a.report(app, B, cid, "proof")
    app.db.exec("UPDATE users SET balance=? WHERE id=?", 2**63 - 1, OWNER)
    with pytest.raises(ValueError):
        a.decide(app, A, sid, True)
    assert app.db.user(B)["balance"] == 0 and a.campaign(app.db, cid)["held"] == 1
    assert app.db.scalar("SELECT count(*) FROM ad_events") == 1
