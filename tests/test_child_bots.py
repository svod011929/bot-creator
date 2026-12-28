"""Сценарии дочерних ботов (кликер, реф, звёздный) на фейковой сессии."""
import time

import pytest
from aiogram.methods import AnswerCallbackQuery, CopyMessage, SendMessage

from child import compact
from child.__main__ import build_dispatcher
from child.core import ChildApp
from child.files import write_config, write_setting
from child.money import to_minor
from tests.conftest import cb_update, msg_update

OWNER = 1
A, B = 10, 20


def make(tmp_path, template, bot):
    write_config(tmp_path, {"token": "42:TEST", "template": template, "owner_id": OWNER, "username": "kid_bot",
                            "vip": False, "creator_username": "creator_bot"})
    app = ChildApp(tmp_path)
    dp = build_dispatcher(app)

    async def feed(update):
        await dp.feed_update(bot, update)

    return app, feed


async def test_clicker(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    welcome = session.of(SendMessage)[-1]
    assert "Бот создан в @creator_bot" in welcome.text
    kb = [b.text for row in welcome.reply_markup.inline_keyboard for b in row]
    assert "👆 Кликать" in kb and "💸 Вывод" in kb and "⚙️ Админка" not in kb

    await feed(cb_update(A, "tap"))
    assert app.db.user(A)["balance"] == to_minor(1) and app.db.user(A)["clicks"] == 1
    await feed(cb_update(A, "tap"))  # слишком быстро — антиспам
    assert app.db.user(A)["clicks"] == 1
    time.sleep(0.3)
    app.set("click_reward", 200)
    await feed(cb_update(A, "tap"))
    assert app.db.user(A)["balance"] == to_minor(201)

    await feed(cb_update(A, "upg"))  # 100 * 1^2
    assert app.db.user(A)["level"] == 2 and app.db.user(A)["balance"] == to_minor(101)
    await feed(cb_update(A, "upg"))  # 100 * 2^2 = 400 — не хватает
    assert app.db.user(A)["level"] == 2

    await feed(msg_update(A, "🏆 Топ"))
    assert "Топ игроков" in session.texts()[-1]


async def test_withdraw_flow(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    app.set("min_withdraw", 50)
    await feed(msg_update(A, "/start"))
    await feed(msg_update(A, "💸 Вывод"))
    assert "Минимальная сумма" in session.texts()[-1]
    app.db.add_balance(A, to_minor(100))
    await feed(msg_update(A, "💸 Вывод"))
    await feed(msg_update(A, "500"))
    assert "Сумма должна быть" in session.texts()[-1]
    await feed(msg_update(A, "60"))
    await feed(msg_update(A, "card 4444"))
    assert app.db.user(A)["balance"] == to_minor(40)
    owner_msg = [m for m in session.of(SendMessage) if m.chat_id == OWNER][-1]
    assert "Заявка на вывод №1" in owner_msg.text
    # отклонение возвращает деньги
    await feed(cb_update(OWNER, "wd:no:1"))
    assert app.db.user(A)["balance"] == to_minor(100)
    await feed(cb_update(OWNER, "wd:ok:1"))  # повторно не обрабатывается
    assert app.db.one("SELECT status FROM withdrawals WHERE id=1")["status"] == "rejected"
    # не-владелец не может решать заявки
    await feed(msg_update(A, "💸 Вывод"))
    await feed(msg_update(A, "50"))
    await feed(msg_update(A, "x"))
    await feed(cb_update(A, "wd:ok:2"))
    assert app.db.one("SELECT status FROM withdrawals WHERE id=2")["status"] == "pending"
    await feed(cb_update(OWNER, "wd:ok:2"))
    assert app.db.one("SELECT status FROM withdrawals WHERE id=2")["status"] == "paid"


async def test_refbot_gate_and_reward(tmp_path, bot, session):
    app, feed = make(tmp_path, "refbot", bot)
    write_setting(tmp_path, "required_channel", "@chan")
    await feed(msg_update(A, "/start"))
    session.member_status = "left"
    await feed(msg_update(B, f"/start r{A}"))
    assert "подпишитесь" in session.texts()[-1]
    assert app.db.user(A)["balance"] == 0  # награда только после подписки
    await feed(msg_update(B, "👥 Пригласить друзей"))
    assert "подпишитесь" in session.texts()[-1]
    await feed(cb_update(B, "chk_sub"))
    assert app.db.user(A)["balance"] == 0
    session.member_status = "member"
    await feed(cb_update(B, "chk_sub"))
    assert app.db.user(A)["balance"] == to_minor(5)
    await feed(cb_update(B, "chk_sub"))  # повторно не начисляется
    assert app.db.user(A)["balance"] == to_minor(5)
    await feed(msg_update(A, "🏆 Топ рефоводов"))
    assert "— 1 👥" in session.texts()[-1]


async def test_starbot_bonus_tasks_admin(tmp_path, bot, session):
    app, feed = make(tmp_path, "starbot", bot)
    await feed(msg_update(OWNER, "/start"))
    kb = [b.text for row in session.of(SendMessage)[-1].reply_markup.inline_keyboard for b in row]
    assert "⚙️ Админка" in kb
    await feed(msg_update(A, "/start"))
    await feed(msg_update(A, "🎁 Ежедневный бонус"))
    assert app.db.user(A)["balance"] == to_minor(0.5)
    await feed(msg_update(A, "🎁 Ежедневный бонус"))
    assert app.db.user(A)["balance"] == to_minor(0.5) and "Следующий бонус" in session.texts()[-1]

    # владелец добавляет задание
    await feed(cb_update(OWNER, "adm:tasks"))
    await feed(cb_update(OWNER, "tadd"))
    await feed(msg_update(OWNER, "Подписка | https://t.me/x | 2 | @x"))
    await feed(cb_update(OWNER, "tsave"))
    assert app.db.scalar("SELECT COUNT(*) FROM tasks") == 1
    await feed(msg_update(A, "📋 Задания"))
    session.member_status = "left"
    await feed(cb_update(A, "task:1"))
    assert app.db.user(A)["balance"] == to_minor(0.5)
    session.member_status = "member"
    await feed(cb_update(A, "task:1"))
    await feed(cb_update(A, "task:1"))
    assert app.db.user(A)["balance"] == to_minor(2.5)

    # не-владелец не видит админку
    session.clear()
    await feed(msg_update(A, "/admin"))
    assert not any("Панель владельца" in t for t in session.texts())

    # настройки владельцем
    await feed(cb_update(OWNER, "set:daily_bonus"))
    await feed(msg_update(OWNER, "1,5"))
    assert app.s["daily_bonus"] == 1.5

    # статистика и рассылка
    await feed(cb_update(OWNER, "adm:stats"))
    assert "Пользователей: 2" in session.texts()[-1]
    await feed(cb_update(OWNER, "adm:bc"))
    await feed(msg_update(OWNER, "Всем привет"))
    await feed(cb_update(OWNER, "adm:bcgo"))
    import asyncio
    for _ in range(50):
        if len(session.of(CopyMessage)) == 2:
            break
        await asyncio.sleep(0.05)
    assert len(session.of(CopyMessage)) == 2


@pytest.mark.parametrize("template", ["clicker", "refbot", "starbot"])
async def test_vip_hides_footer(tmp_path, bot, session, template):
    write_config(tmp_path, {"token": "42:TEST", "template": template, "owner_id": OWNER, "username": "kid_bot",
                            "vip": True, "creator_username": "creator_bot"})
    app = ChildApp(tmp_path)
    dp = build_dispatcher(app)
    await dp.feed_update(bot, msg_update(A, "/start"))
    assert "Бот создан" not in session.of(SendMessage)[-1].text



async def test_owner_user_list_and_ban(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "⚙️ Админка"))
    await feed(cb_update(OWNER, "adm:users:0"))
    assert "Пользователи" in session.texts()[-1]
    await feed(cb_update(OWNER, f"adm:u:{A}"))
    assert str(A) in session.texts()[-1]
    await feed(cb_update(OWNER, f"adm:ban:{OWNER}"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Нельзя забанить владельца"
    await feed(cb_update(OWNER, f"adm:ban:{A}"))
    assert app.db.is_banned(A)
    session.clear()
    await feed(msg_update(A, "👆 Кликать"))
    assert any("Доступ ограничен" in (m or "") for m in session.texts())
    await feed(cb_update(A, "tap"))
    assert app.db.user(A)["clicks"] == 0
    await feed(cb_update(A, "adm:users:0"))
    assert "Пользователи" not in "".join(session.texts())



async def test_owner_admin_is_private_and_setting_is_logged(tmp_path, bot, session):
    from aiogram.methods import SendMessage

    from tests.conftest import msg_update
    app, feed = make(tmp_path, "clicker", bot)
    group = msg_update(OWNER, "⚙️ Админка", chat={"id": -100123, "type": "group", "title": "g"})
    await feed(group)
    assert not any("Панель владельца" in (m or "") for m in session.texts())
    await feed(msg_update(OWNER, "⚙️ Админка"))
    assert "Панель владельца" in session.texts()[-1]
    await feed(cb_update(OWNER, "adm:set"))
    # pick the first setting button if present, otherwise send a known clicker key via state
    await feed(cb_update(OWNER, "set:click_reward"))
    session.clear()
    await feed(msg_update(OWNER, "7"))
    last = session.of(SendMessage)[-1]
    assert "сохранено" in last.text
    buttons = [(b.text, b.callback_data) for row in last.reply_markup.inline_keyboard for b in row]
    assert ("⬅️ К настройкам", "adm:cfg:bonus:0") in buttons
    assert ("⬅️ В панель", "adm:main") in buttons
    rows = app.db.owner_actions()
    assert any(r["action"] == "setting" and r["target"] == "click_reward" for r in rows)


def _inline(msg):
    return [(b.text, b.callback_data, b.url) for row in msg.reply_markup.inline_keyboard for b in row]


async def test_owner_admin_groups_keep_all_actions(tmp_path, bot, session):
    from aiogram.methods import EditMessageText, SendMessage

    write_config(tmp_path, {
        "token": "42:TEST", "template": "clicker", "owner_id": OWNER, "username": "kid_bot",
        "vip": False, "creator_username": "creator_bot", "bot_id": 77,
    })
    app = ChildApp(tmp_path)
    dp = build_dispatcher(app)

    async def feed(update):
        await dp.feed_update(bot, update)

    await feed(msg_update(OWNER, "⚙️ Админка"))
    root = _inline(session.of(SendMessage)[-1])
    assert [(t, d) for t, d, _u in root] == [
        ("📊 Обзор", "adm:g:overview"),
        ("👥 Люди", "adm:g:people"),
        ("💰 Деньги", "adm:g:money"),
        ("🛠 Инструменты", "adm:g:tools"),
        ("💸 Заявки", "adm:wd"),
        ("⚙️ Настройки", "adm:set"),
        ("🎮 Кликер", "adm:g:template"),
        ("🏠 Главная", compact.HOME),
    ]
    await feed(cb_update(OWNER, "adm:g:template"))
    actions = _inline(session.of(EditMessageText)[-1])
    assert ("📋 Задания", "adm:tasks", None) in actions
    assert ("🎯 События", None, "https://t.me/creator_bot?start=events_77") in actions

    await feed(cb_update(OWNER, "adm:g:overview"))
    overview = _inline(session.of(EditMessageText)[-1])
    assert ("📊 Статистика", "adm:stats", None) in overview
    assert ("⬅️ Назад", "adm:main", None) in overview

    await feed(cb_update(OWNER, "adm:g:people"))
    people = _inline(session.of(EditMessageText)[-1])
    assert ("👤 Пользователи", "adm:users:0", None) in people
    assert ("📜 Журнал", "adm:olog:0", None) in people

    await feed(cb_update(OWNER, "adm:g:money"))
    money = _inline(session.of(EditMessageText)[-1])
    assert ("💸 Заявки", "adm:wd", None) in money
    assert all(d != "adm:bc" for _t, d, _u in money)

    await feed(cb_update(OWNER, "adm:g:tools"))
    tools = _inline(session.of(EditMessageText)[-1])
    assert ("⚙️ Настройки", "adm:set", None) in tools
    assert ("📢 Рассылка", "adm:bc", None) in tools
    assert ("🎯 События", None, "https://t.me/creator_bot?start=events_77") in tools
    assert ("🎨 Оформление", None, "https://t.me/creator_bot?start=pres_77") in tools
    assert ("🔒 Настроить подписку в конструкторе", None, "https://t.me/creator_bot?start=sub_77") in tools


async def test_owner_user_filters(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    await feed(msg_update(B, "/start"))
    app.db.set_banned(B, True)
    await feed(cb_update(OWNER, "adm:users:0:banned"))
    assert "забаненные" in session.texts()[-1] and "всего 1" in session.texts()[-1]
    await feed(cb_update(OWNER, f"adm:u:{A}"))
    assert "ожидают" in session.texts()[-1]


async def test_owner_rights_follow_config_without_restart(tmp_path, bot, session):
    from child.files import read_config, write_config
    from child.withdrawals import is_owner

    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(A, "/start"))
    assert app.is_owner(OWNER) and is_owner(app, OWNER)
    cfg = read_config(tmp_path)
    cfg["owner_id"] = A
    write_config(tmp_path, cfg)
    assert app.owner_id == A
    assert app.is_owner(A) and not app.is_owner(OWNER)
    await feed(msg_update(OWNER, "⚙️ Админка"))
    assert not any("Панель владельца" in (t or "") for t in session.texts())
    await feed(msg_update(A, "⚙️ Админка"))
    assert any("Панель владельца" in (t or "") for t in session.texts())
