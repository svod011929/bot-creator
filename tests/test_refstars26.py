from urllib.parse import parse_qs, urlparse

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from child import checks
from child import refstars2 as ui
from child.core import ChildApp, admin_kb
from child.files import write_config
from child.inline_nav import menu_callback
from child.star_withdrawals import submit
from creator.config import Config
from creator.db import DB
from creator.supervisor import Supervisor
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B
from tests.test_refstars_79 import setup


def buttons(kb):
    return [b for row in kb.inline_keyboard for b in row]


def routes(kb):
    return {b.callback_data for b in buttons(kb) if b.callback_data}


def test_new_bot_default(tmp_path):
    cfg = Config(data_dir=tmp_path)
    db = DB(cfg.db_path)
    db.upsert_user(OWNER, None, "Owner")
    sup = Supervisor(db, cfg)
    for i, template in enumerate(("starbot", "starbot", "refbot"), 1):
        bid = db.materialize_draft(db.create_draft(OWNER, template, f"{i}:TEST", f"test{i}_bot", "Test"), 10)
        if i == 2:
            db.conn.execute("delete from kv where key=?", (f"refstars:default:{bid}",))
        path = sup.write_files(bid)
        app = ChildApp(path)
        assert ui.enabled(app) is (i == 1)
        if i == 1:
            app.db._set_meta(ui.KEY, "1")
            sup.write_files(bid)
            assert not ui.enabled(app)
        app.db.conn.close()
    db.conn.close()


async def test_switch_preview_and_transfer(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    assert not ui.enabled(app)
    assert "adm:g:template" in routes(admin_kb(app))
    await feed(cb_update(OWNER, "adm:g:template"))
    assert "rs2:panel" in routes(session.of(EditMessageText)[-1].reply_markup)
    await feed(cb_update(A, "rs2:on"))
    assert not ui.enabled(app)
    await feed(cb_update(OWNER, "rs2:panel"))
    assert "rs2:on" in routes(session.of(EditMessageText)[-1].reply_markup)
    await feed(cb_update(OWNER, "rs2:preview"))
    assert "Предпросмотр" in session.of(EditMessageText)[-1].text and not ui.enabled(app)
    await feed(cb_update(OWNER, "rs2:on"))
    assert ui.enabled(app)
    write_config(tmp_path, {**app.cfg, "owner_id": B})
    await feed(cb_update(OWNER, "rs2:off"))
    assert ui.enabled(app)
    await feed(cb_update(B, "rs2:off"))
    assert not ui.enabled(app)
    await feed(cb_update(A, "rs2:refresh"))
    assert "/menu" in session.of(AnswerCallbackQuery)[-1].text
    app.db.conn.close()


async def test_balance_and_links(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    app.set("ref_reward", 1.25)
    app.set("welcome", "<здравствуйте> & друзья")
    db = app.db
    db.add_balance(A, 3125)
    db.upsert_user(31, None, "Waiting", A)
    await feed(msg_update(32, f"/start r{A}"))
    db._set_meta("gifts:enabled", "1")
    gift = checks.issue(db, A, 100, 5, None, "a"*24)
    checks.claim(db, B, gift["code"])
    wid = submit(db, cb_update(A, "x").callback_query.from_user, 1500, "test", "⭐")
    def ledger():
        return [list(map(tuple, db.all("select * from " + t))) for t in
                ("users", "withdrawals", "payout_jobs", "gift_checks", "gift_receipts", "rs_applicants")]
    before = ledger()
    await feed(cb_update(OWNER, "rs2:on"))
    await feed(msg_update(A, "/menu"))
    page = session.of(SendMessage)[-1]
    assert "12.5 ⭐" in page.text and "15 ⭐" in page.text and "&lt;здравствуйте&gt;" in page.text
    assert "Подтверждено: <b>1</b>" in page.text and "На проверке: <b>1</b>" in page.text
    assert "1.25 ⭐" in page.text and "⚙️ Админка" not in str(page.reply_markup)
    assert parse_qs(urlparse(buttons(page.reply_markup)[0].url).query)["url"] == [f"https://t.me/kid_bot?start=r{A}"]
    route = f"wh:detail:mine:0:{wid}"
    assert route in routes(page.reply_markup)
    await feed(cb_update(A, route))
    assert "15 ⭐" in session.of(EditMessageText)[-1].text
    await feed(cb_update(A, ui.PROFILE))
    assert "12.5 ⭐" in session.of(SendMessage)[-1].text
    await feed(cb_update(A, "rs2:friends"))
    assert "Мои друзья" in session.of(EditMessageText)[-1].text
    await feed(cb_update(A, "rs2:more"))
    from tests.test_child_b3 import traverse
    first = routes(session.of(EditMessageText)[-1].reply_markup)
    all_routes = await traverse(feed, session, A, first | routes(app.menu(A)), "rs2:more:")
    assert routes(app.classic_menu(A)) - {ui.HOME} <= all_routes
    await feed(cb_update(A, menu_callback(app.template.BTN_EARN)))
    assert "Мои друзья" in session.of(SendMessage)[-1].text
    await feed(cb_update(A, "rs2:refresh"))
    assert "12.5 ⭐" in session.of(EditMessageText)[-1].text
    assert before == ledger()
    db.conn.close()
    app = ChildApp(tmp_path)
    assert ui.enabled(app) and app.db.user(A)["balance"] == 1250
    assert app.db.resolve_withdrawal(wid, False) and not app.db.resolve_withdrawal(wid, False)
    assert app.db.user(A)["balance"] == 2750
    assert checks.cancel(app.db, A, gift["id"]) == 400
    app.db.conn.close()


async def test_private_and_repeat(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    await feed(cb_update(OWNER, "rs2:on"))
    for _ in range(2):
        await feed(msg_update(40, f"/start r{A}"))
    assert app.db.user(A)["balance"] == 100
    count = len(session.of(EditMessageText))
    await feed(cb_update(A, "rs2:refresh", chat={"id": -7, "type": "group"}))
    assert len(session.of(EditMessageText)) == count
    assert ui.WITHDRAW in routes(app.menu(A))
    await feed(cb_update(A, "rs2:friends"))
    assert "Подтверждено: <b>1</b>" in session.of(EditMessageText)[-1].text
    app.db.conn.close()
