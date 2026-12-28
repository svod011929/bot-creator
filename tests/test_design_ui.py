"""Dispatcher scenarios for the real creator and child routes with fake Telegram."""
from __future__ import annotations

import json

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from child import design, templates
from child.files import _atomic_write, write_setting
from creator import design as store
from creator.presentation import callback as brand_callback
from creator.states import Cabinet
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import A, make
from tests.test_creator_selection import OWNER, selection_fixture  # noqa: F401

OTHER = 200
TOKEN = "123456789:AAEexampleexampleexampleexample12345"


def add_bot(ctx, template="clicker", uid=OWNER):
    ctx.db.upsert_user(uid, None, "Fixture")
    draft = ctx.db.create_draft(uid, template, TOKEN, "fixture_bot", "Fixture")
    bid = ctx.db.materialize_draft(draft, 200)
    return bid, ctx.sup.write_files(bid)


def last(session):
    return [r for r in session.requests if isinstance(r, (EditMessageText, SendMessage))][-1]


def buttons(session):
    return [b for row in last(session).reply_markup.inline_keyboard for b in row if b.callback_data]


async def press(feed, session, action, uid=OWNER):
    data = next(b.callback_data for b in buttons(session) if b.callback_data.endswith(":" + action))
    assert len(data.encode()) <= 64
    await feed(cb_update(uid, data))
    return data


@pytest.mark.parametrize("template", templates.TEMPLATE_MODULES)
async def test_real_card_entry_and_layout_publication(selection, template):
    ctx, feed, session, state = selection
    bid, path = add_bot(ctx, template)
    rows = templates.load(template).menu_rows(None)
    before = (path / "config.json").read_bytes()
    await feed(cb_update(OWNER, f"b:{bid}:g:content"))
    assert f"dsg:{bid}:open" in [b.callback_data for b in buttons(session)]
    await press(feed, session, "open")
    assert "Конструктор меню · 5A" in last(session).text
    await press(feed, session, "layout")
    old = await press(feed, session, "mode:focus")
    await feed(cb_update(OWNER, old))  # stale screen must not change draft
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    await press(feed, session, "order")
    await press(feed, session, f"first:{len(design.labels(rows)) - 1}")
    await press(feed, session, "layout")
    await press(feed, session, "home")
    await press(feed, session, "preview")
    assert "Предпросмотр" in last(session).text
    assert not (path / design.FILE).exists()
    await press(feed, session, "confirm")
    applied = await press(feed, session, "apply")
    doc = design.read_document(path, template, rows)
    assert doc["current"]["mode"] == "focus"
    assert doc["current"]["order"][0] == design.labels(rows)[-1]
    assert await state.get_state() is None
    assert (path / "config.json").read_bytes() == before
    raw = (path / design.FILE).read_bytes()
    await feed(cb_update(OWNER, applied))
    assert (path / design.FILE).read_bytes() == raw
    assert session.of(AnswerCallbackQuery)[-1].show_alert


async def test_page_edit_preview_publication_and_restore(selection):
    ctx, feed, session, _state = selection
    bid, path = add_bot(ctx)
    rows = templates.load("clicker").menu_rows(None)
    await feed(cb_update(OWNER, f"dsg:{bid}:open"))
    await press(feed, session, "pages")
    await press(feed, session, "page:0")
    await press(feed, session, "input:0")
    await feed(msg_update(OWNER, "title only"))
    assert "Первая строка" in last(session).text
    await feed(msg_update(OWNER, "FAQ\nПривет <b>&"))
    assert "&lt;b&gt;&amp;" in last(session).text
    await press(feed, session, "pages")
    await press(feed, session, "toggle")
    await press(feed, session, "home")
    await press(feed, session, "confirm")
    await press(feed, session, "apply")
    doc = design.read_document(path, "clicker", rows)
    assert doc["current"]["enabled"]
    assert doc["current"]["pages"][0]["text"] == "Привет <b>&"
    await feed(cb_update(OWNER, f"dsg:{bid}:open"))
    await press(feed, session, "history")
    await press(feed, session, f"restore:{design.INITIAL}")
    assert design.read_document(path, "clicker", rows) == doc
    await press(feed, session, "confirm")
    await press(feed, session, "apply")
    assert not design.read_document(path, "clicker", rows)["current"]["enabled"]


async def test_copy_only_after_explicit_publication(selection):
    ctx, feed, session, _ = selection
    source, src = add_bot(ctx)
    dest, dst = add_bot(ctx)
    foreign, _ = add_bot(ctx, uid=OTHER)
    rows = templates.load("clicker").menu_rows(None)
    _, binding, initial = store.document(ctx, OWNER, source, rows)
    value = design.change_design(initial["current"], rows, "mode", "focus")
    store.publish(ctx, OWNER, source, rows, expected=initial["revision"], binding=binding, value=value)
    original = (src / design.FILE).read_bytes()
    await feed(cb_update(OWNER, f"dsg:{dest}:open"))
    await press(feed, session, "copy:0")
    assert not any(b.callback_data.endswith(f":take:{foreign}") for b in buttons(session))
    await press(feed, session, f"take:{source}")
    assert not (dst / design.FILE).exists()
    await press(feed, session, "confirm")
    await press(feed, session, "apply")
    assert design.read_document(dst, "clicker", rows)["current"] == value
    assert (src / design.FILE).read_bytes() == original


async def test_unrelated_form_and_foreign_private_or_group_access(selection):
    ctx, feed, session, state = selection
    bid, path = add_bot(ctx)
    await state.set_state(Cabinet.lave_amount)
    await state.set_data({"sentinel": "keep"})
    await feed(cb_update(OWNER, f"dsg:{bid}:open"))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    assert await state.get_state() == Cabinet.lave_amount.state
    assert await state.get_data() == {"sentinel": "keep"}
    await feed(cb_update(OTHER, f"dsg:{bid}:open"))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    await state.clear()
    raw = cb_update(OWNER, f"dsg:{bid}:open").model_dump(exclude_none=True)
    raw["callback_query"]["message"]["chat"].update(type="group", id=-123)
    await feed(Update.model_validate(raw))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    assert not (path / design.FILE).exists()
    assert await state.get_state() is None


async def test_transfer_between_preview_and_publish_denies(selection):
    ctx, feed, session, state = selection
    bid, path = add_bot(ctx)
    await feed(cb_update(OWNER, f"dsg:{bid}:open"))
    await press(feed, session, "layout")
    await press(feed, session, "mode:focus")
    await press(feed, session, "home")
    await press(feed, session, "confirm")
    ctx.db.upsert_user(OTHER, None, "New owner")
    ctx.db.transfer_bot(bid, OTHER)
    ctx.sup.write_files(bid)
    await press(feed, session, "apply")
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    assert not (path / design.FILE).exists()
    await state.clear()


@pytest.mark.parametrize("template", ["microtasks", "digishop"])
async def test_existing_greeting_studio_works_for_text_only_templates(selection, template):
    ctx, feed, session, _ = selection
    bid, path = add_bot(ctx, template)
    await feed(cb_update(OWNER, brand_callback(bid, "home")))
    assert "Настройте приветствие" in last(session).text
    await press(feed, session, "presets")
    await press(feed, session, "choose:current:0")
    field = next(b.callback_data for b in buttons(session) if ":field:welcome:" in b.callback_data)
    await feed(cb_update(OWNER, field))
    await feed(msg_update(OWNER, "Приветствие <b>&"))
    confirmation = next(b.callback_data for b in buttons(session) if ":confirm:" in b.callback_data)
    await feed(cb_update(OWNER, confirmation))
    action = next(b.callback_data for b in buttons(session) if ":apply:" in b.callback_data)
    await feed(cb_update(OWNER, action))
    values = json.loads((path / "settings.json").read_text())
    assert values["welcome"] == "Приветствие <b>&" and "launch_scene" not in values


def publish_child_design(app, *, enabled=True, revision="abcdef0123456789"):
    rows = app.template.menu_rows(app)
    value = design.change_design(design.default_design(rows), rows, "first", len(design.labels(rows)) - 1)
    value = design.change_design(value, rows, "mode", "focus")
    value = design.change_design(value, rows, "page", (0, {"title": "FAQ", "text": "Hello <b>&"}))
    if enabled:
        value = design.change_design(value, rows, "enabled")
    doc = {**design.initial_document(app.info.key, rows), "current": value, "revision": revision, "owner": app.owner_id}
    _atomic_write(app.dir / design.FILE, doc)
    return doc


@pytest.mark.parametrize("template", templates.TEMPLATE_MODULES)
async def test_child_menu_and_public_page_use_published_design(tmp_path, bot, session, template):
    app, feed = make(tmp_path, template, bot)
    await feed(msg_update(A, "/start"))
    doc = publish_child_design(app)
    await feed(msg_update(A, "/menu"))
    menu = [[b.text for b in row] for row in last(session).reply_markup.inline_keyboard]
    assert menu[0] == [doc["current"]["order"][0]]
    assert design.BTN_PAGES in design.labels(menu)
    assert "👤 Профиль" in design.labels(menu) and ("💳 Кошелёк" if template == "gram" else "💸 Вывод") in design.labels(menu)
    assert "⚙️ Админка" not in design.labels(menu)
    await feed(msg_update(A, design.BTN_PAGES))
    assert "Разделы" in last(session).text
    data = await press(feed, session, "0", A)
    assert "Hello &lt;b&gt;&amp;" in last(session).text
    publish_child_design(app, enabled=False, revision="b" * 16)
    await feed(cb_update(A, data))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    await feed(msg_update(A, "/menu"))
    assert design.BTN_PAGES not in [b.text for row in last(session).reply_markup.inline_keyboard for b in row]


async def test_child_pages_do_not_bypass_gate_or_accept_in_group(tmp_path, bot, session):
    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(A, "/start"))
    doc = publish_child_design(app)
    await feed(msg_update(A, design.BTN_PAGES, chat={"id": -100123, "type": "group", "title": "Fixture"}))
    assert "личный чат" in last(session).text
    write_setting(app.dir, "required_channel", "@chan")
    session.member_status = "left"
    await feed(cb_update(A, f"dpage:{doc['revision']}:0"))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    assert "Hello" not in last(session).text
