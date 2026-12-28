"""Экспорт списка «Мои боты» (кнопка «📤 Экспорт»)."""
import html

from aiogram.methods import EditMessageText, SendMessage

from tests.conftest import cb_update, msg_update
from tests.test_bot_list import OTHER, OWNER

pytest_plugins = ("tests.test_bot_list",)  # фикстура listing

HEADER = "ID;username;template;status;users"


def _last_keyboard(w):
    for m in reversed(w.session.requests):
        if isinstance(m, (EditMessageText, SendMessage)) and m.reply_markup is not None:
            return m.reply_markup.inline_keyboard
    raise AssertionError("no keyboard")


def _button(w, ending):
    return next(b.callback_data for row in _last_keyboard(w) for b in row if (b.callback_data or "").endswith(ending))


async def _export(w, uid=OWNER):
    since = len(w.session.requests)
    await w.feed(cb_update(uid, _button(w, ":export")))
    return [m.text for m in w.session.requests[since:] if isinstance(m, SendMessage)]


def _rows(messages):
    """Строки данных экспорта из всех сообщений (без заголовка «📤 Экспорт» и шапки CSV)."""
    out = []
    for text in messages:
        assert text.startswith("<pre>") and text.endswith("</pre>")
        inner = html.unescape(text[len("<pre>"):-len("</pre>")])
        for line in inner.split("\n"):
            if line.startswith("📤 Экспорт") or line == HEADER or not line:
                continue
            out.append(line)
    return out


def _ids(rows):
    return [int(r.split(";")[0]) for r in rows if r[0].isdigit()]


async def test_export_lists_all_owner_bots_across_pages(listing):
    w = listing
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    messages = await _export(w)
    assert len(messages) == 1
    ids = _ids(_rows(messages))
    assert ids == sorted(w.ids) and len(ids) == 21  # 3 страницы по 10, удалённый бот не попал
    assert HEADER in html.unescape(messages[0])


async def test_export_respects_status_filter(listing):
    w = listing
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    await w.feed(cb_update(OWNER, _button(w, ":filter")))
    await w.feed(cb_update(OWNER, _button(w, ":f:error")))
    rows = _rows(await _export(w))
    expected = sorted(r["id"] for r in w.ctx.db.all(
        "SELECT id FROM bots WHERE owner_id=? AND deleted=0 AND status='error'", OWNER))
    assert expected
    assert _ids(rows) == expected
    assert all(r.split(";")[3] == "error" for r in rows)


async def test_export_escapes_html_in_username(listing):  # noqa: F811
    w = listing
    nasty = '<b>&"x'
    w.ctx.db.update_bot(w.ids[0], username=nasty)
    messages = await _export_after_open(w)
    text = messages[0]
    assert nasty not in text
    assert html.escape(nasty) in text


async def _export_after_open(w):
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    return await _export(w)


async def test_export_splits_long_list_into_several_messages(listing, monkeypatch):
    w = listing
    monkeypatch.setattr("creator.handlers.bot_list.EXPORT_CHUNK", 300)
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    messages = await _export(w)
    assert len(messages) > 1
    for i, text in enumerate(messages):
        assert f"📤 Экспорт ({i + 1}/{len(messages)})" in html.unescape(text)
        assert len(html.unescape(text[len("<pre>"):-len("</pre>")])) <= 300 + 40
    assert _ids(_rows(messages)) == sorted(w.ids)


async def test_export_excludes_other_owners_bots(listing):
    w = listing
    others = {r["id"] for r in w.ctx.db.all("SELECT id FROM bots WHERE owner_id=? AND deleted=0", OTHER)}
    assert others
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    ids = set(_ids(_rows(await _export(w))))
    assert not ids & others

    await w.feed(msg_update(OTHER, "🤖 Мои боты"))
    other_ids = set(_ids(_rows(await _export(w, OTHER))))
    assert other_ids == others


async def test_export_page_guard_adds_cut_note(listing, monkeypatch):
    w = listing
    monkeypatch.setattr("creator.handlers.bot_list.EXPORT_MAX_PAGES", 0)
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    rows = _rows(await _export(w))
    assert len(_ids(rows)) == 10  # одна страница
    assert rows[-1] == "… Список обрезан: показано 10 из 21 ботов."


async def test_card_shows_hosting_ended_warning(listing):
    w = listing
    w.ctx.db.update_bot(w.ids[0], hosting_balance=0)
    await w.feed(cb_update(OWNER, f"b:{w.ids[0]}:open"))
    texts = [m.text for m in w.session.requests if isinstance(m, (EditMessageText, SendMessage))]
    assert "⚠️ Хостинг закончился" in texts[-1]
    assert "Мало пользователей" not in texts[-1]


async def test_export_honors_template_filter(listing):
    w = listing
    await w.feed(msg_update(OWNER, "🤖 Мои боты"))
    await w.feed(cb_update(OWNER, _button(w, ":filter")))
    await w.feed(cb_update(OWNER, _button(w, ":tpl")))
    await w.feed(cb_update(OWNER, _button(w, ":t:refbot")))
    rows = _rows(await _export(w))
    assert len(rows) == 7 and all(r.split(";")[2] == "refbot" for r in rows)
