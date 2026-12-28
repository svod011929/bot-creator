"""New UX routes through the real Dispatcher with the existing fake Telegram session."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator.states import CreateBot
from tests.conftest import cb_update, msg_update
from tests.test_creator_selection import OWNER, selection_fixture  # noqa: F401

TOKEN = "123456789:AAEexampleexampleexampleexample12345"


def latest(session):
    return [r for r in session.requests if isinstance(r, (SendMessage, EditMessageText))][-1]


def buttons(session):
    return [b for row in latest(session).reply_markup.inline_keyboard for b in row]


def paths(session):
    return [b.callback_data for b in buttons(session) if b.callback_data]


def group_callback(uid, route):
    raw = cb_update(uid, route).model_dump(exclude_none=True)
    raw["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group"}
    return Update.model_validate(raw)


async def test_workspace_new_and_existing_owner(selection):
    ctx, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "/menu"))
    assert buttons(session)[0].callback_data == "home:create"
    draft = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
    bot_id = ctx.db.materialize_draft(draft, 500)
    ctx.db.update_bot(bot_id, status="running")
    await feed(msg_update(OWNER, "🏠 Главная"))
    assert buttons(session)[0].callback_data == "home:bots"
    assert "Ваши боты: <b>1</b>" in latest(session).text
    assert "Запущено: 1" in latest(session).text
    assert TOKEN not in latest(session).text
    assert await state.get_state() is None


@pytest.mark.parametrize("route,expected", [
    ("home:main", "Главная"), ("home:create", "Выберите шаблон"), ("home:bots", "Ваши боты"),
    ("home:cabinet", "Мой кабинет"), ("home:partners", "Партнёрская программа"),
    ("home:market", "Перепродажа"), ("home:info", "Информация"), ("home:github", "GitHub"),
])
async def test_workspace_all_routes_and_no_mutations(selection, route, expected):
    ctx, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "/menu"))
    before = ctx.db.conn.total_changes
    await feed(cb_update(OWNER, route))
    assert expected in latest(session).text
    assert ctx.db.conn.total_changes == before
    assert await state.get_state() is None
    assert all(len(p.encode()) <= 64 for p in paths(session))
    assert "home:main" in paths(session) or route == "home:main"


@pytest.mark.parametrize("route", ["home:main", "home:create", "home:bots", "home:cabinet", "home:partners",
                                  "home:market", "home:info", "home:github"])
async def test_old_workspace_button_cannot_interrupt_active_wizard(selection, route):
    _, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    await state.set_state("Admin:price")
    await state.set_data({"keep": "fixture"})
    session.clear()
    await feed(cb_update(OWNER, route))
    assert "Завершите текущую настройку" in session.of(AnswerCallbackQuery)[-1].text
    assert not session.of(EditMessageText)
    assert await state.get_state() == "Admin:price"
    assert await state.get_data() == {"keep": "fixture"}


@pytest.mark.parametrize("command", ["/start", "/menu", "🏠 Главная", "💼 Мой кабинет", "👥 Партнёры", "🔨 Создать бота"])
async def test_new_private_screens_not_disclosed_in_group(selection, command):
    ctx, feed, session, _ = selection
    await feed(msg_update(OWNER, "/start"))
    ctx.db.change_balance(OWNER, 12345678, "topup")
    session.clear()
    await feed(msg_update(OWNER, command, chat={"id": -100123, "type": "group"}))
    assert session.texts()
    assert "личный чат" in session.texts()[-1]
    assert "123 456,78 ₽" not in session.texts()[-1]
    assert "start=ref" not in session.texts()[-1]
    assert latest(session).reply_markup is None


@pytest.mark.parametrize("route", ["home:main", "home:cabinet", "home:partners", "home:create", "home:bots", "tpl:clicker",
                                  "create", "cab:main", "bal:create:1", "home:github"])
async def test_private_callbacks_reject_groups(selection, route):
    ctx, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    ctx.db.change_balance(OWNER, 12345678, "topup")
    before = ctx.db.user(OWNER)["balance"]
    session.clear()
    await feed(group_callback(OWNER, route))
    assert session.of(AnswerCallbackQuery)
    assert not session.of(EditMessageText) and not session.of(SendMessage)
    assert await state.get_state() is None
    assert ctx.db.user(OWNER)["balance"] == before


@pytest.mark.parametrize("has_bots", [False, True])
async def test_creator_github_roundtrip(selection, has_bots):
    ctx, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    if has_bots:
        draft = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
        ctx.db.materialize_draft(draft, 500)
    await feed(msg_update(OWNER, "/menu"))
    original = paths(session)
    entries = [b for b in buttons(session) if b.text == "Хочу такой же Креатор"]
    assert len(entries) == 1 and entries[0].callback_data == "home:github"
    await feed(cb_update(OWNER, entries[0].callback_data))
    assert "⭐" in latest(session).text and "Star" in latest(session).text
    assert [b.url for b in buttons(session) if b.url] == ["https://github.com/svod011929/bot-creator/tree/main"]
    assert paths(session) == ["home:main"]
    await feed(cb_update(OWNER, "home:main"))
    assert paths(session) == original
    assert await state.get_state() is None


async def test_cabinet_projection_and_copy_buttons(selection):
    ctx, feed, session, _ = selection
    await feed(msg_update(OWNER, "/start"))
    ctx.db.change_balance(OWNER, 100000, "topup")
    ctx.db.change_balance(OWNER, 23456, "ref")
    await feed(cb_update(OWNER, "home:cabinet"))
    assert "Баланс: <b>1 234,56 ₽</b>" in latest(session).text
    assert "Доступно к выводу: <b>234,56 ₽</b>" in latest(session).text
    assert any(b.copy_text and b.copy_text.text == str(OWNER) for b in buttons(session))
    await feed(cb_update(OWNER, "home:partners"))
    assert any(b.copy_text and b.copy_text.text.endswith(f"start=ref{OWNER}") for b in buttons(session))


async def test_menu_explicitly_cancels_state_but_unknown_callback_does_not(selection):
    _, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    await state.set_state(CreateBot.token)
    await state.set_data({"template": "clicker"})
    await feed(msg_update(OWNER, "/menu"))
    assert await state.get_state() is None and await state.get_data() == {}
    session.clear()
    await feed(cb_update(OWNER, "home:<secret>"))
    assert "устарела" in session.of(AnswerCallbackQuery)[-1].text
    assert not session.texts()


async def test_template_details_preserve_features(selection):
    from creator.template_selection import DESCRIPTIONS
    ctx, feed, session, state = selection
    ctx.db.kv_set("price:PRICE_GRAM","100")
    await feed(msg_update(OWNER, "/start"))
    for key, description in DESCRIPTIONS.items():
        await feed(cb_update(OWNER, f"tpl:{key}"))
        assert description in latest(session).text
        assert "<blockquote expandable>" in latest(session).text
        assert "Шаг 2/3" in latest(session).text
        assert any(b.url == "https://t.me/BotFather" for b in buttons(session))
        assert await state.get_state() == CreateBot.token.state
        await feed(cb_update(OWNER, "create"))
        assert await state.get_state() is None


async def test_checkout_shows_cost_and_does_not_expose_token(selection, monkeypatch):
    ctx, feed, session, _ = selection
    await feed(msg_update(OWNER, "/start"))
    validator = AsyncMock(return_value=("fixture_bot", f"Fixture <b>{TOKEN}</b>"))
    monkeypatch.setattr(ctx, "validate_token", validator)
    await feed(cb_update(OWNER, "tpl:clicker"))
    await feed(msg_update(OWNER, TOKEN))
    assert "шаг 3/3" in latest(session).text
    assert "К оплате: <b>225 ₽</b>" in latest(session).text
    assert "не хватает 225 ₽" in latest(session).text
    assert TOKEN not in latest(session).text
    assert paths(session) == ["cab:topup", "cancel"]
    assert ctx.db.scalar("SELECT COUNT(*) FROM drafts") == 1
    assert not ctx.db.user_bots(OWNER)


async def test_token_check_does_not_replace_changed_wizard(selection, monkeypatch):
    ctx, feed, session, state = selection
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "tpl:clicker"))

    async def changed(token):
        await state.set_state("Info:report")
        await state.set_data({"keep": "current"})
        return "fixture_bot", "Fixture"

    monkeypatch.setattr(ctx, "validate_token", changed)
    await feed(msg_update(OWNER, TOKEN))
    assert "Настройка изменилась" in latest(session).text
    assert ctx.db.scalar("SELECT COUNT(*) FROM drafts") == 0
    assert await state.get_state() == "Info:report"
    assert await state.get_data() == {"keep": "current"}


async def test_list_identifies_bots_and_card_hides_raw_error(selection):
    ctx, feed, session, _ = selection
    await feed(msg_update(OWNER, "/start"))
    draft = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
    bot_id = ctx.db.materialize_draft(draft, 0)
    ctx.db.update_bot(bot_id, status="error", last_error="SECRET_RAW_ERROR")
    await feed(cb_update(OWNER, "home:bots"))
    assert any("@fixture_bot" in b.text and b.callback_data == f"b:{bot_id}:open" for b in buttons(session))
    await feed(cb_update(OWNER, f"b:{bot_id}:open"))
    assert "Хостинг закончился" in latest(session).text
    assert "Зафиксирована ошибка запуска" in latest(session).text
    assert "SECRET_RAW_ERROR" not in latest(session).text and TOKEN not in latest(session).text
    ctx.db.kv_set("price:HOSTING_DAY_PRICE", "0")
    await feed(cb_update(OWNER, f"b:{bot_id}:open"))
    assert "безлимит" in latest(session).text and "Хостинг закончился" not in latest(session).text
