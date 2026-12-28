"""Child UX 3B routes on the project's fake Telegram dispatcher."""
from __future__ import annotations

import pytest
from aiogram.methods import SendMessage

from child import compact, digishop_store
from child.files import read_config, write_config
from child.money import to_minor
from child.workspace import BTN_HOME, GUIDES
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B, make


def last_message(session):
    return session.of(SendMessage)[-1]


def inline(message):
    return [b for row in message.reply_markup.inline_keyboard for b in row]


@pytest.mark.parametrize("template", GUIDES)
async def test_home_and_profile_for_all_templates(tmp_path, bot, session, template):
    app, feed = make(tmp_path, template, bot)
    app.set("welcome", "Настроенный текст <b>&")
    await feed(msg_update(A, "/start"))
    app.db.add_balance(A, 12345)
    await feed(msg_update(A, "/menu"))
    message = last_message(session)
    assert "Главная" in message.text and "Настроенный текст &lt;b&gt;&amp;" in message.text
    hints = {"gram": "Тренировка", "clicker": "Нажатий", "refbot": "скопируйте ссылку", "starbot": "Бонус доступен",
             "microtasks": "первое задание", "digishop": "Открытых заказов нет"}
    assert hints[template] in message.text
    assert ("123.45" in message.text) == (template != "digishop")
    labels = [b.text for row in message.reply_markup.inline_keyboard for b in row]
    if "☰ Ещё" in labels:
        from tests.test_admin_navigation_ui import latest
        await feed(cb_update(A, "sections:0"))
        labels.extend(b.text for b in inline(latest(session)))
    assert BTN_HOME in labels and "⚙️ Админка" not in labels
    for row in app.template.menu_rows(app):
        assert all(label in labels for label in row)
    await feed(msg_update(A, "👤 Профиль"))
    message = last_message(session)
    assert "123.45" in message.text and "Профиль" in message.text
    buttons = inline(message)
    assert any(b.callback_data == "wh:list:mine:0" for b in buttons)
    copies = [b.copy_text.text for b in buttons if b.copy_text is not None]
    assert str(A) in copies and f"https://t.me/kid_bot?start=r{A}" in copies
    await feed(msg_update(A, BTN_HOME))
    assert "Главная" in last_message(session).text


@pytest.mark.parametrize("template", GUIDES)
async def test_owner_panel_and_live_transfer(tmp_path, bot, session, template):
    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(A, "/start"))
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "/admin"))
    message = last_message(session)
    assert "Панель владельца" in message.text and "Пользователей: <b>2</b>" in message.text
    assert {b.callback_data for b in inline(message) if b.callback_data} == {
        "adm:g:overview", "adm:g:people", "adm:g:money", "adm:g:tools", "adm:wd", "adm:set",
        "adm:g:template", compact.HOME,
    }
    cfg = read_config(tmp_path)
    cfg["owner_id"] = B
    write_config(tmp_path, cfg)
    session.clear()
    await feed(msg_update(OWNER, "/admin"))
    await feed(cb_update(OWNER, "adm:main"))
    assert not any("Панель владельца" in text for text in session.texts())
    await feed(msg_update(B, "/start"))
    await feed(msg_update(B, "/admin"))
    assert "Панель владельца" in last_message(session).text


@pytest.mark.parametrize("command", ["/menu", BTN_HOME, "/profile", "👤 Профиль"])
async def test_personal_navigation_is_private(tmp_path, bot, session, command):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    app.db.add_balance(A, 987654)
    session.clear()
    await feed(msg_update(A, command, chat={"id": -100123, "type": "group", "title": "g"}))
    assert "личный чат" in last_message(session).text
    assert "9876.54" not in last_message(session).text and "start=r" not in last_message(session).text


@pytest.mark.parametrize("template,label", [
    ("clicker", "👥 Пригласить"), ("refbot", "👥 Пригласить друзей"),
    ("starbot", "⭐ Заработать звёзды"), ("microtasks", "👥 Пригласить"),
])
async def test_referral_copy_links_and_single_reward(tmp_path, bot, session, template, label):
    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(A, "/start"))
    await feed(msg_update(A, label))
    links = [b.copy_text.text for b in inline(last_message(session)) if b.copy_text is not None]
    assert links == [f"https://t.me/kid_bot?start=r{A}"]
    payload = links[0].split("?start=")[1]
    await feed(msg_update(B, f"/start {payload}"))
    reward = to_minor(app.s["ref_reward"])
    assert app.db.user(A)["balance"] == reward
    await feed(msg_update(B, "/menu"))
    await feed(msg_update(B, BTN_HOME))
    assert app.db.user(A)["balance"] == reward
    assert app.db.referrals(A) == 1


async def test_menu_does_not_consume_withdrawal_details(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    app.set("min_withdraw", 10)
    app.db.add_balance(A, 10000)
    await feed(msg_update(A, "💸 Вывод"))
    await feed(msg_update(A, "30"))
    await feed(msg_update(A, BTN_HOME))
    await feed(msg_update(A, "example destination"))
    assert app.db.scalar("SELECT COUNT(*) FROM withdrawals") == 0
    assert app.db.user(A)["balance"] == 10000
    await feed(msg_update(A, "💸 Вывод"))
    await feed(msg_update(A, "30"))
    await feed(msg_update(A, "real destination"))
    assert app.db.scalar("SELECT COUNT(*) FROM withdrawals") == 1
    assert app.db.user(A)["balance"] == 7000


async def test_menu_does_not_submit_microtask_proof(tmp_path, bot, session):
    app, feed = make(tmp_path, "microtasks", bot)
    await feed(msg_update(A, "/start"))
    app.db.exec(
        "INSERT INTO micro_tasks(title,description,reward,proof_types,approval_mode,repeat_mode,created_at) "
        "VALUES('Test','',100,'[\"text\"]','auto','once',1)"
    )
    await feed(cb_update(A, "mt:do:1"))
    await feed(msg_update(A, BTN_HOME))
    await feed(msg_update(A, "example proof"))
    assert app.db.scalar("SELECT COUNT(*) FROM micro_submissions") == 0
    assert app.db.user(A)["balance"] == 0
    await feed(cb_update(A, "mt:do:1"))
    await feed(msg_update(A, "actual proof"))
    assert app.db.scalar("SELECT COUNT(*) FROM micro_submissions") == 1
    assert app.db.user(A)["balance"] == 100


async def test_menu_does_not_create_product_from_active_form(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "ds:add"))
    await feed(msg_update(OWNER, BTN_HOME))
    for value in ("Example", "description", "1.50", "secret"):
        await feed(msg_update(OWNER, value))
    assert app.db.scalar("SELECT COUNT(*) FROM shop_products") == 0


async def test_new_menu_keeps_subscription_gate(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    app.set("required_channel", "@chan")
    session.member_status = "left"
    await feed(msg_update(A, "/start"))
    session.clear()
    await feed(msg_update(A, "/menu"))
    assert "подпишитесь" in last_message(session).text.lower()
    assert "Баланс бота" not in last_message(session).text


async def test_store_catalog_does_not_expose_product_contents(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    digishop_store.add_product(app.db, "Товар", "Описание", 499, "SECRET_CONTENT")
    await feed(msg_update(A, "/start"))
    await feed(msg_update(A, "🛒 Каталог"))
    message = last_message(session)
    assert "Страница 1 из 1" in message.text and "Товар" in message.text
    assert "SECRET_CONTENT" not in message.text
    assert app.db.scalar("SELECT COUNT(*) FROM shop_orders") == 0


@pytest.mark.parametrize("data,uid", [("ds:buy:1", A), ("ds:o:1", A), ("ds:v:1", A), ("ds:my:0", A),
                                      ("ds:ap:1:0", OWNER), ("ds:a:0", OWNER), ("ds:add", OWNER)])
async def test_store_personal_and_owner_callbacks_are_private(tmp_path, bot, session, data, uid):
    from aiogram.methods import AnswerCallbackQuery
    from aiogram.types import Update

    app, feed = make(tmp_path, "digishop", bot)
    digishop_store.add_product(app.db, "Товар", "Описание", 499, "SECRET_CONTENT")
    app.db.upsert_user(A, "buyer", "Buyer", None)
    order, _ = digishop_store.create_order(app.db, A, 1)
    app.db.exec("UPDATE shop_orders SET status='paid' WHERE id=?", order["id"])
    update = cb_update(uid, data).model_dump(mode="json", by_alias=True, exclude_none=True)
    update["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    session.clear()
    await feed(Update.model_validate(update))
    assert "личный чат" in session.of(AnswerCallbackQuery)[-1].text
    assert not any("SECRET_CONTENT" in text for text in session.texts())
    assert app.db.one("SELECT status FROM shop_orders WHERE id=?", order["id"])["status"] == "paid"


@pytest.mark.parametrize("template", GUIDES)
async def test_report_periods(tmp_path, bot, session, template):
    from aiogram.methods import EditMessageText

    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(OWNER, "/start"))
    for key, label in (("overview", "7 дней"), ("day", "24 часа"), ("month", "30 дней")):
        await feed(cb_update(OWNER, "adm:g:" + key))
        page = session.of(EditMessageText)[-1]
        assert label in page.text and "Новые пользователи: <b>1</b>" in page.text
        assert "adm:main" in {b.callback_data for b in inline(page)}
    before = len(session.of(EditMessageText))
    await feed(cb_update(A, "adm:g:month"))
    assert len(session.of(EditMessageText)) == before
    app.db.conn.close()
