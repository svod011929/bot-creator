from concurrent.futures import ThreadPoolExecutor

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from child import rs28
from child.core import admin_kb
from child.files import write_config
from tests.conftest import cb_update, msg_update
from tests.test_refstars_79 import OWNER, A, B, setup


def routes(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


async def test_manual_queue(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    for uid in (A, B, OWNER):
        db.add_balance(uid, 4000)
    x = db.create_withdrawal(A, 1500, "secret", currency="⭐")
    j = db.create_withdrawal(
        OWNER,
        500,
        "provider",
        currency="₽",
        method="demo",
        payout=dict(method="demo", bot_id=1, status="submitted", destination="hidden"),
    )
    y = db.create_withdrawal(B, 2200, "private", currency="⭐")
    db.exec("UPDATE withdrawals SET created_at=100")
    assert not rs28.position(db, j)
    assert "ожидание" not in rs28.queue_line(db, y)
    assert rs28.position(db, x)["place"] == 1
    assert rs28.position(db, y)["place"] == 2
    await feed(cb_update(A, "r8:set:30"))
    assert not rs28.interval(db)
    await feed(cb_update(OWNER, "r8:set:30"))
    await feed(msg_update(B, "/queue"))
    screen = session.of(SendMessage)[-1].text
    assert "2 из 2" in screen and "1 ч" in screen and "secret" not in screen
    await feed(cb_update(B, f"wh:detail:mine:0:{y}"))
    assert "2 из 2" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, "r8:queue:manual:0"))
    assert "Место 2" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, "r8:queue:jobs:0"))
    assert "Отправлено" in session.of(EditMessageText)[-1].text
    for _ in range(2):
        await feed(cb_update(OWNER, f"wd:no:{x}:0"))
    assert db.user(A)["balance"] == 4000
    assert "1 из 1" in rs28.queue_line(db, y)
    assert db.user(B)["balance"] == 1800
    assert db.payout_job(j)["status"] == "submitted"
    db.conn.close()


async def test_balance_controls(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    assert "adm:g:template" in routes(admin_kb(app))
    await feed(cb_update(OWNER, "adm:g:template"))
    assert "r8:panel" in routes(session.of(EditMessageText)[-1].reply_markup)
    await feed(cb_update(OWNER, f"adm:u:{A}"))
    assert f"r8:user:{A}" in routes(session.of(EditMessageText)[-1].reply_markup)
    await feed(cb_update(OWNER, f"r8:add:{A}"))
    await feed(msg_update(OWNER, "10,55 Компенсация <1>"))
    page = session.of(SendMessage)[-1]
    assert "&lt;1&gt;" in page.text
    token = routes(page.reply_markup)[0]
    assert not db.user(A)["balance"]
    await feed(cb_update(B, token))
    assert not db.user(A)["balance"]
    for _ in range(2):
        await feed(cb_update(OWNER, token))
    assert db.user(A)["balance"] == 1055
    await feed(cb_update(OWNER, f"r8:sub:{A}"))
    await feed(msg_update(OWNER, "10,56 Исправление"))
    assert "Недостаточно" in session.of(SendMessage)[-1].text
    await feed(msg_update(OWNER, "0,55 Исправление"))
    token = routes(session.of(SendMessage)[-1].reply_markup)[0]
    await feed(cb_update(OWNER, token))
    assert db.user(A)["balance"] == 1000
    assert db.scalar("select count(*) from rs28_changes") == 2
    assert db.scalar("select count(*) from owner_actions where action='balance'") == 2
    await feed(cb_update(OWNER, f"r8:changes:{A}:0"))
    assert "Исправление" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, f"r8:add:{A}"))
    await feed(msg_update(OWNER, "1 проверка"))
    key = routes(session.of(SendMessage)[-1].reply_markup)[0]
    db.add_balance(A, 1)
    await feed(cb_update(OWNER, key))
    assert "изменился" in session.of(AnswerCallbackQuery)[-1].text
    await feed(cb_update(OWNER, "r8:cancel"))
    assert db.user(A)["balance"] == 1001
    db.conn.close()


async def test_private_transfer(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    await feed(cb_update(OWNER, f"r8:add:{A}"))
    await feed(msg_update(OWNER, "1 Тест"))
    token = routes(session.of(SendMessage)[-1].reply_markup)[0]
    write_config(tmp_path, {**app.cfg, "owner_id": B})
    before = len(session.of(EditMessageText))
    for action in (token, "r8:panel", "r8:fin:0:0", f"r8:user:{A}", "r8:queue:manual:0"):
        await feed(cb_update(OWNER, action))
        await feed(cb_update(B, action, chat=dict(id=-42, type="group")))
    assert len(session.of(EditMessageText)) == before
    assert not app.db.user(A)["balance"]
    app.db.conn.close()


async def test_dashboard(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    db.add_balance(A, 10000)
    w = db.create_withdrawal(A, 1111, "details", currency="old & co")
    db.resolve_withdrawal(w, True)
    db.exec("update withdrawals set resolved_at=1")
    db.create_withdrawal(A, 2222, "details", currency="⭐")
    for route in ["r8:panel", "r8:speed", f"r8:user:{A}", f"r8:friends:{A}:0", f"r8:history:{A}:0", "r8:fin:7:0"]:
        n = len(session.of(EditMessageText))
        await feed(cb_update(OWNER, route))
        assert len(session.of(EditMessageText)) == n + 1
        assert all(len(s.encode()) <= 64 for s in routes(session.of(EditMessageText)[-1].reply_markup))
    text = session.of(EditMessageText)[-1].text
    assert "22.22 ⭐" in text and "11.11" not in text and "66.67 ⭐" in text
    await feed(cb_update(OWNER, "r8:fin:0:0"))
    assert "11.11 old &amp; co" in session.of(EditMessageText)[-1].text
    await feed(cb_update(OWNER, "r8:find"))
    await feed(msg_update(OWNER, f"№{w}"))
    assert f"wh:detail:completed:0:{w}" in routes(session.of(SendMessage)[-1].reply_markup)
    db.conn.close()


async def test_atomic(tmp_path, bot):
    app, _ = await setup(tmp_path, bot)
    db = app.db
    draft = dict(actor=OWNER, uid=A, token="abc", delta=1, previous=0, reason="reason", currency="⭐", until=rs28.now() + 60)
    with pytest.raises(ValueError):
        rs28.apply_change(app, OWNER, dict(draft, until=0), "abc")

    def attempt(_):
        try:
            return rs28.apply_change(app, OWNER, draft, "abc")
        except ValueError:
            return 0

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    assert db.user(A)["balance"] == 1
    db.add_balance(A, -1)
    with pytest.raises(ValueError):
        rs28.apply_change(app, OWNER, draft, "abc")
    assert db.user(A)["balance"] == 0
    db.conn.close()
