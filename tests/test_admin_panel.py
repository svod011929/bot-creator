"""Admin-only main-menu entry and read-only admin navigation (fake Telegram session)."""
import hashlib
import time

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401

MENU = ["✨ Создать первого бота", "🛒 Готовые боты", "💼 Кабинет", "❓ Помощь", "Ещё ⋯", "Хочу такой же Креатор"]
ADMIN_BTN = "🛠 Админ-панель"


def reply_kb(m):
    return [b.text for row in m.reply_markup.inline_keyboard for b in row]


def confirmed_button(m, label, prefix):
    value, = [v for text, v in inline(m) if text == label]
    assert value.startswith(prefix) and 0 < len(value.encode()) <= 64
    return value


def inline(m):
    return [(b.text, b.callback_data) for row in m.reply_markup.inline_keyboard for b in row]


def seed_bots(ctx, n, owner=OWNER, status="running"):
    ctx.db.upsert_user(owner, "sample_owner", "Sample Owner")
    with ctx.db.tx() as c:
        for i in range(n):
            c.execute("INSERT INTO bots(owner_id,template,token,username,title,status,desired,created_at) "
                      "VALUES(?,?,?,?,?,?,1,?)", (owner, "clicker", f"t{i}", f"Sample_{i}_bot", "x", status, int(time.time())))
    return [r["id"] for r in ctx.db.all("SELECT id FROM bots ORDER BY id")]


def snapshot(ctx):
    rows = []
    for (name,) in ctx.db.all("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        rows.append((name, sorted(map(repr, map(tuple, ctx.db.all(f'SELECT * FROM "{name}"'))))))
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def group(uid, text):
    return msg_update(uid, text, chat={"id": -100123, "type": "group", "title": "g"})


async def test_menu_shows_admin_button_only_to_admins(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    assert reply_kb(session.of(SendMessage)[-1]) == MENU
    await feed(msg_update(ADMIN, "/start"))
    assert reply_kb(session.of(SendMessage)[-1]) == MENU + [ADMIN_BTN]
    await feed(msg_update(ADMIN, "/cancel"))
    assert reply_kb(session.of(SendMessage)[-1]) == MENU + [ADMIN_BTN]
    await feed(msg_update(OWNER, "/cancel"))
    assert reply_kb(session.of(SendMessage)[-1]) == MENU
    ctx.cfg.admin_ids.discard(ADMIN)
    await feed(msg_update(ADMIN, "/start"))
    assert reply_kb(session.of(SendMessage)[-1]) == MENU


async def test_admin_button_opens_panel_and_resets_own_state(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    await feed(cb_update(ADMIN, "tpl:clicker"))  # waiting for a token
    session.clear()
    await feed(msg_update(ADMIN, ADMIN_BTN))
    assert "Админ-панель" in session.texts()[-1]
    assert not ctx.db.scalar("SELECT COUNT(*) FROM drafts")
    await feed(msg_update(ADMIN, "123456789:AAEexampleexampleexampleexample12345"))
    assert not ctx.db.scalar("SELECT COUNT(*) FROM drafts")  # token FSM was left


async def test_non_admin_and_removed_admin_get_nothing(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 2)
    await feed(msg_update(OWNER, "/start"))
    ctx.db.upsert_user(ADMIN, None, "Admin")
    before = snapshot(ctx)
    session.clear()
    for upd in (msg_update(OWNER, ADMIN_BTN), msg_update(OWNER, "/admin"), cb_update(OWNER, "a:main"),
                cb_update(OWNER, "a:bots:0"), cb_update(OWNER, "a:bot:1"), cb_update(OWNER, f"a:user:{OWNER}"),
                cb_update(OWNER, "a:botfind"), cb_update(OWNER, "a:ulist:0:all"), cb_update(OWNER, "a:alog:0"),
                cb_update(OWNER, "a:lave:0"), cb_update(OWNER, "a:bots:0:deleted"), cb_update(OWNER, "a:problems"),
                cb_update(OWNER, "a:bcb"), cb_update(OWNER, "a:bcbgo"),
                cb_update(OWNER, "a:restartall"), cb_update(OWNER, "a:restartall:yes")):
        await feed(upd)
    assert not any("Админ" in (t or "") or "Бот ID" in (t or "") for t in session.texts())
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:botfind"))
    ctx.cfg.admin_ids.discard(ADMIN)
    session.clear()
    await feed(msg_update(ADMIN, "1"))
    await feed(cb_update(ADMIN, "a:bot:1"))
    await feed(msg_update(ADMIN, ADMIN_BTN))
    assert not any("Бот ID" in (t or "") or "Админ-панель" in (t or "") for t in session.texts())
    assert snapshot(ctx) == before


async def test_group_chat_is_refused(env):  # noqa: F811
    ctx, feed, session = env
    await feed(group(ADMIN, "/admin"))
    await feed(group(ADMIN, ADMIN_BTN))
    assert not any("Админ-панель" in (t or "") for t in session.texts())


async def test_overview_counts_recorded_status_without_money(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 3)
    seed_bots(ctx, 1, status="error")
    await feed(msg_update(ADMIN, "/admin"))
    text = session.texts()[-1]
    assert "Ботов: <b>4</b>" in text and "в БД running: 3" in text and "Ошибки: 1" in text
    assert "По супервизору:" in text and "₽" not in text


async def test_bot_list_paging_is_bounded(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 23)
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:bots"))
    first = inline(session.of(EditMessageText)[-1])
    shown = [d for _, d in first if d.startswith("a:bot:")]
    assert shown == [f"a:bot:{i}" for i in sorted(ids, reverse=True)[:10]]
    assert ("➡️", "a:bots:1") in first and "1/3" in session.of(EditMessageText)[-1].text
    await feed(cb_update(ADMIN, "a:bots:2"))
    last = inline(session.of(EditMessageText)[-1])
    assert [d for _, d in last if d.startswith("a:bot:")] == [f"a:bot:{i}" for i in sorted(ids, reverse=True)[20:]]
    assert ("⬅️", "a:bots:1") in last and not any(d == "a:bots:3" for _, d in last)
    await feed(cb_update(ADMIN, "a:bots:99"))
    assert "3/3" in session.of(EditMessageText)[-1].text
    await feed(cb_update(ADMIN, "a:bots:x"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Кнопка устарела"


async def test_bot_lookup_by_id_and_username(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 3)
    await feed(msg_update(ADMIN, "/admin"))
    before = snapshot(ctx)
    await feed(cb_update(ADMIN, "a:botfind"))
    await feed(msg_update(ADMIN, str(ids[1])))
    assert f"Бот ID {ids[1]}" in session.texts()[-1]
    await feed(cb_update(ADMIN, "a:botfind"))
    await feed(msg_update(ADMIN, "@sample_2_BOT"))
    assert f"Бот ID {ids[2]}" in session.texts()[-1]
    await feed(cb_update(ADMIN, "a:botfind"))
    await feed(msg_update(ADMIN, "999999"))
    assert "не найден" in session.texts()[-1]
    await feed(msg_update(ADMIN, "<b>bad name</b>"))
    assert "<b>" not in session.texts()[-1] and "ID" in session.texts()[-1]
    await feed(msg_update(ADMIN, "/cancel"))
    session.clear()
    await feed(msg_update(ADMIN, str(ids[0])))
    assert not any("Бот ID" in (t or "") for t in session.texts())
    assert snapshot(ctx) == before


async def test_owner_and_bot_cross_links_are_read_only(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 12)
    await feed(msg_update(ADMIN, "/admin"))
    before = snapshot(ctx)
    await feed(cb_update(ADMIN, f"a:bot:{ids[0]}"))
    card = inline(session.of(EditMessageText)[-1])
    assert ("👤 Владелец", f"a:user:{OWNER}") in card
    await feed(cb_update(ADMIN, f"a:user:{OWNER}"))
    user = inline(session.of(EditMessageText)[-1])
    assert "sample_owner" in session.of(EditMessageText)[-1].text
    links = [d for _, d in user if d.startswith("a:bot:")]
    assert len(links) == 10 and links[0] == f"a:bot:{ids[0]}"
    assert ("⚙️ Управление",f"a:manage:user:{OWNER}") in user
    await feed(cb_update(ADMIN,f"a:manage:user:{OWNER}"))
    assert ("💰 Изменить баланс",f"a:ubal:{OWNER}") in inline(session.of(EditMessageText)[-1])
    await feed(cb_update(ADMIN, "a:user:424242"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Не найден"
    for bad in ("a:user:x", "a:bot:x", "a:bot:", "a:bot:1:zzz:1"):
        await feed(cb_update(ADMIN, bad))
    assert snapshot(ctx) == before


async def test_user_catalog_filters_and_journal(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.upsert_user(OWNER, "ownerx", "Owner X")
    ctx.db.change_balance(OWNER, 10000, "test", "seed")
    ctx.db.set_banned(OWNER, True)
    ctx.db.log_admin(ADMIN, "ban", target=str(OWNER), detail="test")
    await feed(msg_update(ADMIN, "/start"))
    session.clear()
    await feed(cb_update(ADMIN, "a:users"))
    assert "Пользователи" in session.texts()[-1]
    await feed(cb_update(ADMIN, "a:ulist:0:banned"))
    assert "забаненные" in session.texts()[-1]
    await feed(cb_update(ADMIN, f"a:user:{OWNER}"))
    assert "забанен" in session.texts()[-1]
    await feed(cb_update(ADMIN, "a:alog:0"))
    assert "Журнал" in session.texts()[-1]
    assert str(OWNER) in session.texts()[-1]



async def test_bot_filters_and_deleted_are_view_only(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 2)
    ctx.db.delete_bot(ids[0])
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:bots:0:clicker"))
    assert "кликер" in session.of(EditMessageText)[-1].text
    await feed(cb_update(ADMIN, "a:bots:0:deleted"))
    text = session.of(EditMessageText)[-1].text
    assert "удалённые" in text
    await feed(cb_update(ADMIN, f"a:bot:{ids[0]}"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Не найден"
    assert ctx.db.bot(ids[0]) is None


async def test_lavepay_summary_hides_keys(env):  # noqa: F811
    from creator.secretbox import box_for, encrypt
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    blob = encrypt(box_for(ctx.cfg.data_dir, ""), "LAVE-99-k8Vn3pQxxxxxxxxxxxxxxxxxxxx")
    ctx.db.upsert_owner_lavepay_shop(
        1, OWNER, blob, merchant_id=99, merchant_name="ShopOne", status="active",
        payouts_enabled=True, usdt_balance="12.5",
    )
    session.clear()
    await feed(cb_update(ADMIN, "a:lave:0"))
    text = session.texts()[-1]
    assert "ShopOne" in text and "12.5" in text
    assert "LAVE-" not in text and "k8Vn" not in text and "key_blob" not in text
    assert "не показываются" in text


async def test_user_history_and_balance_refresh(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.upsert_user(OWNER, "ownerx", "Owner X")
    ctx.db.change_balance(OWNER, 5000, "test", "seed")
    await feed(msg_update(ADMIN, "/start"))
    await feed(cb_update(ADMIN, f"a:user:{OWNER}"))
    await feed(cb_update(ADMIN, f"a:uhist:{OWNER}:0"))
    assert "История операций" in session.texts()[-1]
    assert "seed" in session.texts()[-1]



def _child_users(ctx, bot_id, users):
    from child.db import ChildDB
    path = ctx.sup.bot_dir(bot_id)
    path.mkdir(parents=True, exist_ok=True)
    db = ChildDB(path / "bot.db")
    for uid, flags in users:
        db.upsert_user(uid, f"u{uid}", f"U{uid}", None)
        if flags.get("blocked"):
            db.exec("UPDATE users SET blocked=1 WHERE id=?", uid)
        if flags.get("banned"):
            db.set_banned(uid, True)
    db.conn.close()


async def test_child_bots_broadcast_preview_confirm_and_access(env, monkeypatch):  # noqa: F811
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.methods import CopyMessage, SendMessage

    from creator import bot_broadcast as bcb
    ctx, feed, session = env
    monkeypatch.setattr(bcb, "SEND_PAUSE", 0)
    ids = seed_bots(ctx, 3)
    for i, bid in enumerate(ids):
        ctx.db.conn.execute(
            "UPDATE bots SET token=? WHERE id=?",
            (f"10000{i}:TEST-CHILD-TOKEN-PLACEHOLDER-{i}", bid),
        )
    # ids[0] active users 10, 11; 11 blocked
    _child_users(ctx, ids[0], [(10, {}), (11, {"blocked": True})])
    # ids[1] user 10 again (other bot) and 12 banned, 13 active
    _child_users(ctx, ids[1], [(10, {}), (12, {"banned": True}), (13, {})])
    # ids[2] deleted — listed then deleted, should be skipped
    _child_users(ctx, ids[2], [(14, {})])
    ctx.db.delete_bot(ids[2])

    # non-admin cannot start or confirm
    await feed(msg_update(OWNER, "/start"))
    session.clear()
    await feed(cb_update(OWNER, "a:bcb"))
    await feed(msg_update(OWNER, "секретный текст"))
    await feed(cb_update(OWNER, "a:bcbgo"))
    assert not any("Предпросмотр рассылки по дочерним" in (x or "") for x in session.texts())
    assert not any(m.text == "секретный текст" for m in session.of(SendMessage))

    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:bcb"))
    assert "дочерних ботов" in session.texts()[-1]
    # message without confirm must not send
    session.clear()
    await feed(msg_update(ADMIN, "Новости клуба"))
    preview = session.texts()[-1]
    assert "Предпросмотр рассылки по дочерним ботам" in preview
    assert "Всего получателей: 3" in preview  # 10 and (not 11) from bot0; 10 and 13 (not 12) from bot1
    assert "Ботов с получателями: 2" in preview
    assert ("✅ Отправить 3", "a:bcbgo") in inline(session.of(SendMessage)[-1])
    assert not any(m.chat_id in (10, 13) and m.text == "Новости клуба" for m in session.of(SendMessage))

    # flaky first send to user 10 of the first bot is retried, not skipped
    orig = session.make_request
    retried = {"n": 0}

    async def flaky(bot, method, timeout=None):
        if isinstance(method, SendMessage) and method.chat_id == 10 and method.text == "Новости клуба" and retried["n"] == 0:
            retried["n"] += 1
            raise TelegramRetryAfter(method=method, message="retry", retry_after=0)
        return await orig(bot, method, timeout)

    session.make_request = flaky  # type: ignore[method-assign]
    await feed(cb_update(ADMIN, "a:bcbgo"))
    await bcb.drain()
    delivered = [m for m in session.of(SendMessage) if m.text == "Новости клуба"]
    chats = sorted(m.chat_id for m in delivered)
    assert chats == [10, 10, 13]
    assert not session.of(CopyMessage)
    assert retried["n"] == 1
    # no second wave on a repeat confirm
    session.clear()
    await feed(cb_update(ADMIN, "a:bcbgo"))
    await bcb.drain()
    assert not any(m.text == "Новости клуба" for m in session.of(SendMessage))
    # audit log has counts, not tokens
    rows = ctx.db.admin_actions()
    actions = [r["action"] for r in rows]
    assert "broadcast_bots" in actions and "broadcast_bots_done" in actions
    for r in rows:
        if r["action"].startswith("broadcast_bots"):
            assert "token" not in (r["detail"] or "").lower()
            assert ":" not in (r["detail"] or "") or "recipients=" in r["detail"]
            assert "t0" not in (r["detail"] or "") and "TEST" not in (r["detail"] or "")
    done = next(r for r in rows if r["action"] == "broadcast_bots_done")
    assert "delivered=3" in done["detail"]



async def test_bot_lookup_by_owner_id(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, owner=OWNER)
    await feed(msg_update(ADMIN, "/start"))
    session.clear()
    await feed(cb_update(ADMIN, "a:botfind"))
    await feed(msg_update(ADMIN, str(OWNER)))
    text = session.texts()[-1]
    assert "Боты владельца" in text and str(OWNER) in text
    buttons = inline(session.of(SendMessage)[-1])
    assert any(d == f"a:bot:{ids[0]}" for _, d in buttons)
    # a numeric bot id still opens the bot card, not the owner list
    await feed(cb_update(ADMIN, "a:botfind"))
    await feed(msg_update(ADMIN, str(ids[1])))
    assert f"Бот ID {ids[1]}" in session.texts()[-1]


async def test_admin_log_filters_and_price_is_logged(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.log_admin(ADMIN, "ban", target="1")
    ctx.db.log_admin(ADMIN, "balance", target="2")
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:alog:0:ban"))
    text = session.texts()[-1]
    assert "бан" in text and "всего 1" in text
    await feed(cb_update(ADMIN, "a:alog:0:zzz"))
    assert "всего 2" in session.texts()[-1]
    await feed(cb_update(OWNER, "a:alog:0:all"))


async def test_admin_panel_has_submenus_with_all_buttons(env):  # noqa: F811
    ctx, feed, session = env
    from creator.handlers.admin import _group_rows, panel_kb
    top = [b.callback_data for r in panel_kb(ctx, ADMIN).inline_keyboard for b in r]
    assert "a:users" not in top and {"a:g:clients", "a:g:bots", "a:g:more", "a:desk:find"} <= set(top)
    assert "a:g:people" not in top and "a:g:tools" not in top
    inner = {b.callback_data for rows in _group_rows(ctx, ADMIN).values() for r in rows for b in r}
    needed = ("a:users", "a:bots", "a:botfind", "a:bc", "a:bcb", "a:news",
              "a:prices", "a:lave:0", "a:alog:0", "src:home", "a:ideas",
              "contest:view", "a:blreview:0", "a:mg:min", "a:restartall",
              "a:set:gate", "a:set:reward", "a:set:contacts", "ik:home")
    for need in needed:
        assert need in inner
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:g:fin"))
    assert "Финансы" in session.texts()[-1]
    n = len(session.texts())
    await feed(cb_update(OWNER, "a:g:fin"))
    assert len(session.texts()) == n or "Финансы" not in session.texts()[-1]


async def test_admin_bot_lists_show_child_user_counts(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 2)
    _child_users(ctx, ids[0], [(10, {}), (11, {})])
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:g:people"))
    await feed(cb_update(ADMIN, "a:bots"))
    labels = [t for t, _ in inline(session.of(EditMessageText)[-1])]
    assert any(f"ID {ids[0]}" in t and "2 👤" in t for t in labels)
    assert any(f"ID {ids[1]}" in t and "0 👤" in t for t in labels)
    await feed(cb_update(ADMIN, f"a:bot:{ids[0]}"))
    assert "Пользователей: 2" in session.texts()[-1]
    await feed(cb_update(ADMIN, "a:botfind"))
    await feed(msg_update(ADMIN, str(OWNER)))
    labels = [t for t, _ in inline(session.of(SendMessage)[-1])]
    assert any(f"ID {ids[0]}" in t and "2 👤" in t for t in labels)
    assert "Боты владельца" in session.texts()[-1]


async def test_restart_all_requires_confirm_and_logs(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 3)
    called = []

    async def fake_restart_all():
        called.append(True)
        return 3

    ctx.sup.restart_all = fake_restart_all
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:g:tools"))
    await feed(cb_update(ADMIN, "a:restartall"))
    assert "Перезапустить все работающие боты (3)" in session.texts()[-1]
    assert not called
    labels = [t for t, _ in inline(session.of(EditMessageText)[-1])]
    assert any("Да, перезапустить" in t for t in labels)
    await feed(cb_update(ADMIN, "a:restartall:yes"))
    assert called == [True]
    assert "Перезапущено ботов: 3" in session.texts()[-1]
    row = ctx.db.one("SELECT action, detail FROM admin_actions WHERE action='restart_all'")
    assert row["action"] == "restart_all" and row["detail"] == "n=3"


async def test_bot_status_filters_keep_callbacks_and_colors(env):  # noqa: F811
    from aiogram.enums import ButtonStyle

    from creator.handlers.admin import STATUS_FILTERS
    ctx, feed, session = env
    seed_bots(ctx, 1)
    await feed(cb_update(ADMIN, "a:bots"))
    await feed(cb_update(ADMIN, "a:filter:bots:0:all"))
    markup = session.of(EditMessageText)[-1].reply_markup
    by_data = {b.callback_data: b for row in markup.inline_keyboard for b in row}
    for f in STATUS_FILTERS:
        assert f"a:bots:0:{f}" in by_data
    assert by_data["a:bots:0:error"].style == ButtonStyle.DANGER
    assert by_data["a:bots:0:running"].style == ButtonStyle.PRIMARY


async def test_problems_screen_lists_only_error_bots_and_stays_short(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 12, status="error")
    ok = seed_bots(ctx, 1, status="running")[-1]
    nasty = '<b>&"x' * 20
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET last_error=? WHERE status='error'", (nasty,))
    await feed(cb_update(ADMIN, "a:g:people"))
    assert ("⚠️ Проблемные", "a:problems") in inline(session.of(EditMessageText)[-1])
    await feed(cb_update(ADMIN, "a:problems"))
    m = session.of(EditMessageText)[-1]
    assert len(m.text) < 4096 and "<b>&\"x" not in m.text and "&lt;b&gt;" in m.text
    assert "всего в ошибке: 12" in m.text.lower()
    data = [d for _, d in inline(m)]
    assert f"a:bot:{ids[-1]}" in data and f"a:bot:{ok}" not in data
    assert "a:problems:1" in data and "a:g:bots" in data
    await feed(cb_update(ADMIN, "a:problems:1"))
    assert "a:problems:0" in [d for _, d in inline(session.of(EditMessageText)[-1])]
    await feed(cb_update(ADMIN, "a:problems:99"))
    assert len(session.of(EditMessageText)[-1].text) < 4096
    n = len(session.of(EditMessageText))
    await feed(cb_update(OWNER, "a:problems"))
    assert len(session.of(EditMessageText)) == n


# ---------- массовые действия и очистка ----------

def _mk_users(ctx, bot_id, n):
    import sqlite3
    d = ctx.sup.bot_dir(bot_id)
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(d / "bot.db")
    conn.execute("CREATE TABLE users(id INTEGER, balance INTEGER NOT NULL DEFAULT 0)")
    conn.executemany("INSERT INTO users(id) VALUES(?)", [(i,) for i in range(n)])
    conn.commit()
    conn.close()


def _alive(ctx):
    return {r["id"] for r in ctx.db.all("SELECT id FROM bots WHERE deleted=0")}


def _texts(session):
    return [m.text for m in session.of(EditMessageText)]


async def test_problems_screen_has_mass_buttons_only_when_errors_exist(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:problems"))
    assert not [d for _, d in inline(session.of(EditMessageText)[-1]) if d.startswith("a:mass:")]
    seed_bots(ctx, 2, status="error")
    await feed(cb_update(ADMIN, "a:problems"))
    data = [d for _, d in inline(session.of(EditMessageText)[-1])]
    assert {"a:mass:restart_error", "a:mass:stop_error", "a:mass:del_error_ask"} <= set(data)


async def test_mass_actions_reject_non_admin(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 2, status="error")
    for data in ("a:mass:restart_error", "a:mass:stop_error", "a:mass:del_error_ask",
                 f"a:mass:del_error_yes:{len(ids)}", "a:cleanup", "a:cleanup:ask", "a:cleanup:yes:1"):
        n = len(session.of(EditMessageText))
        await feed(cb_update(OWNER, data))
        assert len(session.of(EditMessageText)) == n
    assert _alive(ctx) == set(ids)
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions") == 0


async def test_mass_stop_and_restart_report_failures_and_answer_once(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="error")
    calls = []

    async def fake_stop(bot_id, status="stopped"):
        calls.append(("stop", bot_id))
        if bot_id == ids[1]:
            raise RuntimeError("boom")
        ctx.db.update_bot(bot_id, status="stopped", desired=0)

    monkeypatch.setattr(ctx.sup, "stop", fake_stop)
    await feed(cb_update(ADMIN, "a:mass:stop_error"))
    assert len(session.of(AnswerCallbackQuery)) == 1
    text = session.of(EditMessageText)[-1].text
    assert "Остановлено: 2" in text and f"не удалось: {ids[1]}" in text
    assert [c[1] for c in calls] == ids
    row = ctx.db.all("SELECT detail FROM admin_actions WHERE action='mass_stop_error'")[0]
    assert "ok=2" in row["detail"] and str(ids[1]) in row["detail"]
    assert ctx.db.bot(ids[1])["status"] == "error"

    restarted = []

    async def fake_restart(bot_id, **kw):
        restarted.append(bot_id)

    monkeypatch.setattr(ctx.sup, "restart", fake_restart)
    session.requests.clear()
    await feed(cb_update(ADMIN, "a:mass:restart_error"))
    assert len(session.of(AnswerCallbackQuery)) == 1
    assert restarted == [ids[1]]
    assert "Перезапущено: 1" in session.of(EditMessageText)[-1].text
    assert any(r["action"] == "mass_restart_error" for r in ctx.db.all("SELECT action FROM admin_actions"))


async def test_mass_delete_requires_confirmation_and_reports_failures(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="error")
    running = seed_bots(ctx, 1, status="running")[-1]
    await feed(cb_update(ADMIN, "a:mass:del_error_ask"))
    m = session.of(EditMessageText)[-1]
    assert "3" in m.text and confirmed_button(m, "✅ Да, удалить 3", "a:mass:del_error_yes:")
    assert _alive(ctx) == set(ids) | {running}
    # подтверждение без числа или с устаревшим числом ничего не удаляет
    for data in ("a:mass:del_error_yes", "a:mass:del_error_yes:2"):
        await feed(cb_update(ADMIN, data))
        assert _alive(ctx) == set(ids) | {running}
        assert "Список изменился" in session.of(EditMessageText)[-1].text
    real_delete = ctx.delete_bot

    async def flaky(bot_id):
        if bot_id == ids[0]:
            raise RuntimeError("boom")
        await real_delete(bot_id)

    monkeypatch.setattr(ctx, "delete_bot", flaky)
    route = confirmed_button(session.of(EditMessageText)[-1], "✅ Да, удалить 3", "a:mass:del_error_yes:")
    await feed(cb_update(ADMIN, route))
    text = session.of(EditMessageText)[-1].text
    assert "Удалено ботов в error: 2" in text and f"не удалось: {ids[0]}" in text
    assert _alive(ctx) == {ids[0], running}
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='mass_delete_error'") == 1


async def test_mass_delete_warns_about_hosting_balance_and_empty_list(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:mass:del_error_ask"))
    assert "error нет" in session.of(EditMessageText)[-1].text
    ids = seed_bots(ctx, 2, status="error")
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=5000 WHERE id=?", (ids[0],))
    await feed(cb_update(ADMIN, "a:mass:del_error_ask"))
    assert "остаток хостинга" in session.of(EditMessageText)[-1].text


async def test_cleanup_preview_then_confirm_deletes_only_candidates(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 5, status="stopped")
    _mk_users(ctx, ids[0], 0)
    _mk_users(ctx, ids[1], 1)
    _mk_users(ctx, ids[2], 5)        # много пользователей
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=100 WHERE id=?", (ids[3],))   # есть остаток хостинга
    # ids[4]: bot.db нет — пользователей 0, кандидат
    running = seed_bots(ctx, 1, status="running")[-1]
    await feed(cb_update(ADMIN, "a:cleanup"))
    m = session.of(EditMessageText)[-1]
    assert "Кандидатов: 3" in m.text and ("🗑 Удалить 3", "a:cleanup:ask") in inline(m)
    assert not any(d.endswith(":run") for _, d in inline(m))
    assert _alive(ctx) == set(ids) | {running}
    # «run» без подтверждения ничего не удаляет
    await feed(cb_update(ADMIN, "a:cleanup:run"))
    assert _alive(ctx) == set(ids) | {running}
    # окно подтверждения
    await feed(cb_update(ADMIN, "a:cleanup:ask"))
    m = session.of(EditMessageText)[-1]
    assert "Удалить 3 ботов" in m.text and "необратимо" in m.text
    assert confirmed_button(m, "✅ Да, удалить 3", "a:cleanup:yes:") and ("⬅️ Отмена", "a:cleanup") in inline(m)
    assert _alive(ctx) == set(ids) | {running}
    # устаревшее число: удаления нет
    await feed(cb_update(ADMIN, "a:cleanup:yes:7"))
    await feed(cb_update(ADMIN, "a:cleanup:yes"))
    assert _alive(ctx) == set(ids) | {running}
    route = confirmed_button(session.of(EditMessageText)[-1], "✅ Да, удалить 3", "a:cleanup:yes:")
    await feed(cb_update(ADMIN, route))
    assert "Удалено: 3" in session.of(EditMessageText)[-1].text
    assert _alive(ctx) == {ids[2], ids[3], running}
    assert not ctx.sup.bot_dir(ids[0]).exists()
    assert list((ctx.cfg.data_dir / "deleted").glob(f"{ids[0]}-*"))
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='cleanup_run'") == 1


async def test_cleanup_caps_at_50_and_reports_failures(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 55, status="error")
    await feed(cb_update(ADMIN, "a:cleanup:ask"))
    m = session.of(EditMessageText)[-1]
    assert "Удалить 50 ботов" in m.text and confirmed_button(m, "✅ Да, удалить 50", "a:cleanup:yes:")
    real_delete = ctx.delete_bot
    top = sorted(ids, reverse=True)[:50]

    async def flaky(bot_id):
        if bot_id == top[0]:
            raise RuntimeError("boom")
        await real_delete(bot_id)

    monkeypatch.setattr(ctx, "delete_bot", flaky)
    await feed(cb_update(ADMIN, confirmed_button(m, "✅ Да, удалить 50", "a:cleanup:yes:")))
    text = session.of(EditMessageText)[-1].text
    assert "Удалено: 49" in text and f"не удалось: {top[0]}" in text
    assert len(_alive(ctx)) == 55 - 49


async def test_cleanup_without_candidates_has_no_delete_button(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 1, status="running")
    await feed(cb_update(ADMIN, "a:cleanup"))
    m = session.of(EditMessageText)[-1]
    assert "Кандидатов: 0" in m.text
    assert [d for _, d in inline(m)] == ["a:g:maintenance"]
    await feed(cb_update(ADMIN, "a:cleanup:yes:0"))
    assert "Удалено" not in session.of(EditMessageText)[-1].text


async def test_tools_group_has_cleanup_button(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:g:tools"))
    assert ("🧹 Очистка ботов", "a:cleanup") in inline(session.of(EditMessageText)[-1])


# ---------- третья партия: здоровье в статистике, экспорт проблемных, настройки очистки ----------

async def test_stats_shows_health_counters_and_links(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 2, status="error")
    stopped = seed_bots(ctx, 3, status="stopped")
    seed_bots(ctx, 1, status="running")
    deleted = seed_bots(ctx, 1, status="error")[-1]
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET deleted=1 WHERE id=?", (deleted,))
        c.execute("UPDATE bots SET hosting_balance=700 WHERE id=?", (stopped[0],))
    await feed(cb_update(ADMIN, "a:stats"))
    m = session.of(EditMessageText)[-1]
    assert "Статистика и здоровье" in m.text
    assert "⚠️ Ошибок: 2 · остановлено: 3 · хостинг ≤0: 5" in m.text
    data = [d for _, d in inline(m)]
    assert data == ["a:problems", "a:cleanup", "a:g:system", "a:main"]


async def test_attention_screen_combines_error_stopped_and_hosting_reasons(env):  # noqa: F811
    ctx, feed, session = env
    error_id = seed_bots(ctx, 1, status="error")[-1]
    stopped_id = seed_bots(ctx, 1, status="stopped")[-1]
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=0 WHERE id IN (?, ?)", (error_id, stopped_id))
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    assert "Требуют внимания" in m.text and "хостинг закончился" in m.text
    data = [d for _, d in inline(m)]
    assert f"a:bot:{error_id}" in data and f"a:bot:{stopped_id}" in data


def _attention_ids(m):
    return [d for _, d in inline(m) if d.startswith("a:bot:")]


async def test_attention_zero_hosting_price_ignores_running_zero_balance(env):  # noqa: F811
    ctx, feed, session = env
    running = seed_bots(ctx, 1, status="running")[-1]
    stopped = seed_bots(ctx, 1, status="stopped")[-1]
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=0")
    ctx.db.kv_set("price:HOSTING_DAY_PRICE", "0")
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    ids = _attention_ids(m)
    assert f"a:bot:{stopped}" in ids and f"a:bot:{running}" not in ids
    assert "хостинг закончился" not in m.text and "хостинг: 0" in m.text


async def test_attention_paid_hosting_includes_running_zero_balance(env):  # noqa: F811
    ctx, feed, session = env
    running = seed_bots(ctx, 1, status="running")[-1]
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=0")
    ctx.db.kv_set("price:HOSTING_DAY_PRICE", "450")
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    assert f"a:bot:{running}" in _attention_ids(m)
    assert "хостинг закончился" in m.text and "хостинг: 1" in m.text and "ошибки: 0 · остановлены: 0" in m.text


async def test_attention_summary_counts_and_pagination(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 12, status="error")
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    data = [d for _, d in inline(m)]
    assert "Страница 1/2" in m.text and "ошибки: 12" in m.text
    assert len(_attention_ids(m)) == 10 and "a:attention:1" in data and "a:attention:0" not in data
    await feed(cb_update(ADMIN, "a:attention:1"))
    m = session.of(EditMessageText)[-1]
    data = [d for _, d in inline(m)]
    assert "Страница 2/2" in m.text and len(_attention_ids(m)) == 2
    assert "a:attention:0" in data and "a:attention:2" not in data
    await feed(cb_update(ADMIN, "a:attention:99"))
    assert "Страница 2/2" in session.of(EditMessageText)[-1].text


async def test_attention_stale_button_is_refused(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 1, status="error")
    session.clear()
    await feed(cb_update(ADMIN, "a:attention:x"))
    assert not session.of(EditMessageText)


async def test_attention_empty_state(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 2, status="running")
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=10000")
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    assert "Проблем для внимания нет." in m.text and "Страница 1/1" in m.text
    assert not _attention_ids(m)
    data = [d for _, d in inline(m)]
    assert "a:cleanup" in data and "a:problems" in data and "a:g:bots" in data


async def test_attention_unreadable_bot_db_shows_unknown_users(env):  # noqa: F811
    ctx, feed, session = env
    bot_id = seed_bots(ctx, 1, status="error")[-1]
    path = ctx.sup.bot_dir(bot_id)
    path.mkdir(parents=True, exist_ok=True)
    (path / "bot.db").write_bytes(b"this is not a sqlite database" * 20)
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    labels = [t for t, _ in inline(m)]
    assert any(f"ID {bot_id}" in t and "н/д 👤" in t for t in labels)
    assert "мало пользователей" not in m.text and "нет пользователей" not in m.text


async def test_attention_denied_for_non_admin(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 1, status="error")
    before = snapshot(ctx)
    session.clear()
    await feed(cb_update(OWNER, "a:attention"))
    await feed(cb_update(OWNER, "a:attention:1"))
    assert not any("Требуют внимания" in (t or "") for t in session.texts())
    assert snapshot(ctx) == before


async def test_problems_export_covers_all_pages_escapes_and_splits(env, monkeypatch):  # noqa: F811
    from creator.handlers import admin as admin_mod
    ctx, feed, session = env
    ids = seed_bots(ctx, 25, status="error")
    ok = seed_bots(ctx, 1, status="running")[-1]
    nasty = '<i>&"q\nsecond line'
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET last_error=? WHERE status='error'", (nasty,))
        c.execute("UPDATE bots SET username=? WHERE id=?", ("a<b>_bot", ids[0]))
    await feed(cb_update(ADMIN, "a:problems"))
    assert ("📤 Экспорт списка", "a:problems:export") in inline(session.of(EditMessageText)[-1])
    session.clear()
    await feed(cb_update(ADMIN, "a:problems:export"))
    sent = session.of(SendMessage)
    assert len(sent) == 1
    assert len(session.of(AnswerCallbackQuery)) == 1
    assert session.of(AnswerCallbackQuery)[0].text == "Экспорт отправлен"
    body = sent[0].text
    assert body.startswith("<pre>ID;username;users;error\n")
    for i in ids:
        assert f"\n{i};" in body
    assert f"\n{ok};" not in body
    assert "&lt;i&gt;&amp;" in body and '<i>' not in body and "a&lt;b&gt;_bot" in body
    assert "second line" in body and "\nsecond line" not in body
    assert session.of(EditMessageText) == []
    # разбивка на несколько сообщений без потери строк
    monkeypatch.setattr(admin_mod, "EXPORT_CHUNK", 300)
    session.clear()
    await feed(cb_update(ADMIN, "a:problems:export"))
    sent = session.of(SendMessage)
    assert len(sent) > 1 and len(session.of(AnswerCallbackQuery)) == 1
    rows = []
    for m in sent:
        assert len(m.text) <= 300 + len("<pre></pre>")
        inner = m.text[len("<pre>"):m.text.index("</pre>")]
        rows += inner.split("\n")
    assert rows[0] == "ID;username;users;error" and len(rows) == 26


async def test_problems_export_caps_at_200_and_ignores_non_admin(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 205, status="error")
    await feed(cb_update(OWNER, "a:problems:export"))
    assert session.of(SendMessage) == []
    await feed(cb_update(ADMIN, "a:problems:export"))
    sent = session.of(SendMessage)
    assert "Показаны первые 200 из 205" in sent[-1].text
    rows = sum(m.text.count("\n") for m in sent)  # грубая проверка: строк не меньше 200
    assert rows >= 200


async def test_set_cleanup_screen_and_settings_group_button(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:g:maintenance"))
    assert ("⚙️ Правила очистки", "a:set:cleanup") in inline(session.of(EditMessageText)[-1])
    await feed(cb_update(ADMIN, "a:set:cleanup"))
    m = session.of(EditMessageText)[-1]
    assert "Автоочистка: <b>выключена</b>" in m.text
    assert "Макс. пользователей: <b>1</b>" in m.text
    assert "Дней неактивности (для автоочистки): <b>30</b>" in m.text
    data = [d for _, d in inline(m)]
    assert data == ["a:set:cleanup_toggle", "a:set:in:cleanup_max_users", "a:set:in:cleanup_inactive_days",
                    "a:g:settings"]
    assert ("🔄 Автоочистка вкл/выкл", "a:set:cleanup_toggle") in inline(m)
    n = len(session.of(EditMessageText))
    await feed(cb_update(OWNER, "a:set:cleanup"))
    assert len(session.of(EditMessageText)) == n


async def test_cleanup_settings_input_validation(env):  # noqa: F811
    ctx, feed, session = env
    cases = [
        ("cleanup_max_users", [("5", "5"), ("0", "0"), ("1000", "1000"), ("1001", None), ("-1", None),
                               ("abc", None), ("1.5", None), ("", None)]),
        ("cleanup_inactive_days", [("30", "30"), ("1", "1"), ("3650", "3650"), ("0", None), ("3651", None),
                                   ("-5", None), ("x", None)]),
    ]
    for key, vals in cases:
        for raw, expect in vals:
            before = ctx.db.kv_get(key)
            await feed(cb_update(ADMIN, f"a:set:in:{key}"))
            await feed(msg_update(ADMIN, raw))
            if expect is None:
                assert ctx.db.kv_get(key) == before, (key, raw)
                assert "целое число от" in session.of(SendMessage)[-1].text
            else:
                assert ctx.db.kv_get(key) == expect, (key, raw)
    # не-админ не может менять
    await feed(cb_update(OWNER, "a:set:in:cleanup_max_users"))
    await feed(msg_update(OWNER, "77"))
    assert ctx.db.kv_get("cleanup_max_users") == "1000"


async def test_cleanup_honors_max_users_setting_and_bad_stored_value(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 4, status="stopped")
    _mk_users(ctx, ids[0], 0)
    _mk_users(ctx, ids[1], 3)
    _mk_users(ctx, ids[2], 6)
    _mk_users(ctx, ids[3], 1)
    await feed(cb_update(ADMIN, "a:cleanup"))
    assert "Кандидатов: 2" in session.of(EditMessageText)[-1].text
    ctx.db.kv_set("cleanup_max_users", "5")
    await feed(cb_update(ADMIN, "a:cleanup"))
    m = session.of(EditMessageText)[-1]
    assert "Кандидатов: 3" in m.text and "≤5 пользователей" in m.text
    await feed(cb_update(ADMIN, "a:cleanup:ask"))
    assert confirmed_button(session.of(EditMessageText)[-1], "✅ Да, удалить 3", "a:cleanup:yes:")
    ctx.db.kv_set("cleanup_max_users", "0")
    route = confirmed_button(session.of(EditMessageText)[-1], "✅ Да, удалить 3", "a:cleanup:yes:")
    await feed(cb_update(ADMIN, route))  # настройка изменилась — пересчёт, без удаления
    assert _alive(ctx) == set(ids)
    m = session.of(EditMessageText)[-1]
    assert "Удалить 1 ботов" in m.text and confirmed_button(m, "✅ Да, удалить 1", "a:cleanup:yes:")
    for bad in ("abc", "-3", "5000", "1e3"):
        ctx.db.kv_set("cleanup_max_users", bad)
        ctx.db.kv_set("cleanup_inactive_days", bad)
        await feed(cb_update(ADMIN, "a:set:cleanup"))
        m = session.of(EditMessageText)[-1]
        assert "Макс. пользователей: <b>1</b>" in m.text and "<b>30</b>" in m.text



async def test_users_list_uses_screen_with_header_pagination_and_details(env, bot):  # noqa: F811
    from creator.handlers.admin import _show_user_list
    ctx, feed, session = env
    for i in range(12):
        ctx.db.upsert_user(700000 + i, f"user{i}", f"User {i}")
    await feed(cb_update(ADMIN, "a:users"))
    text = session.of(EditMessageText)[-1].text
    assert text.startswith("<b>👤 Пользователи</b>")
    assert "все · стр. 1/" in text
    assert "· всего " in text
    assert "<blockquote expandable>" in text
    assert "ID 700011 · @user11" in text
    await feed(cb_update(ADMIN, "a:ulist:1:all"))
    assert "стр. 2/" in session.of(EditMessageText)[-1].text
    # empty list
    session.clear()
    cb = cb_update(ADMIN, "a:ulist:0:banned").callback_query.as_(bot)
    object.__setattr__(cb, "message", cb.message.as_(bot))
    await _show_user_list(cb, ctx, 0, "banned")
    text = session.of(EditMessageText)[-1].text
    assert "забаненные" in text and "Пусто" in text
    # search line is kept when a search is passed
    session.clear()
    await _show_user_list(cb, ctx, 0, "all", search="user1")
    text = session.of(EditMessageText)[-1].text
    assert "Поиск: <code>user1</code>" in text


async def test_user_card_buttons_are_colored(env):  # noqa: F811
    from aiogram.enums import ButtonStyle

    ctx, feed, session = env
    ctx.db.upsert_user(OWNER, "sample_owner", "Sample Owner")
    await feed(cb_update(ADMIN, f"a:user:{OWNER}"))
    await feed(cb_update(ADMIN, f"a:manage:user:{OWNER}"))
    markup = session.of(EditMessageText)[-1].reply_markup
    by_data = {b.callback_data: b for row in markup.inline_keyboard for b in row}
    assert by_data[f"a:ubal:{OWNER}"].style == ButtonStyle.PRIMARY
    assert by_data[f"a:uban:{OWNER}"].style == ButtonStyle.DANGER
    ctx.db.set_banned(OWNER, True)
    await feed(cb_update(ADMIN, f"a:user:{OWNER}"))
    await feed(cb_update(ADMIN, f"a:manage:user:{OWNER}"))
    markup = session.of(EditMessageText)[-1].reply_markup
    by_data = {b.callback_data: b for row in markup.inline_keyboard for b in row}
    assert by_data[f"a:uban:{OWNER}"].text.startswith("✅")
    assert by_data[f"a:uban:{OWNER}"].style == ButtonStyle.SUCCESS


# ---------- автоочистка ----------

def _answers(session):
    return len(session.of(AnswerCallbackQuery))


async def test_auto_cleanup_default_off_and_enable_needs_confirmation(env):  # noqa: F811
    ctx, feed, session = env
    assert ctx.db.kv_get("cleanup_auto") is None and ctx.db.kv_get("cleanup_last_run") is None
    n = _answers(session)
    await feed(cb_update(ADMIN, "a:set:cleanup_toggle"))
    assert _answers(session) == n + 1
    m = session.of(EditMessageText)[-1]
    assert "Включить автоочистку?" in m.text and "необратимо" in m.text and "20" in m.text
    assert [(t, d) for t, d in inline(m)] == [("✅ Да, включить", "a:set:cleanup_confirm"),
                                               ("⬅️ Отмена", "a:set:cleanup")]
    assert ctx.db.kv_get("cleanup_auto") is None  # без подтверждения не включается
    n = _answers(session)
    await feed(cb_update(ADMIN, "a:set:cleanup"))  # отмена
    assert _answers(session) == n + 1
    assert "Автоочистка: <b>выключена</b>" in session.of(EditMessageText)[-1].text
    assert ctx.db.kv_get("cleanup_auto") is None


async def test_auto_cleanup_confirm_enables_sets_last_run_and_answers_once(env):  # noqa: F811
    ctx, feed, session = env
    before = int(time.time())
    n = _answers(session)
    await feed(cb_update(ADMIN, "a:set:cleanup_confirm"))
    assert _answers(session) == n + 1
    assert ctx.db.kv_get("cleanup_auto") == "1"
    assert before <= int(ctx.db.kv_get("cleanup_last_run")) <= int(time.time())
    assert "Автоочистка: <b>включена</b>" in session.of(EditMessageText)[-1].text
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='settings' AND target='cleanup_auto'") == 1
    # повторное подтверждение не сдвигает расписание
    ctx.db.kv_set("cleanup_last_run", "123")
    await feed(cb_update(ADMIN, "a:set:cleanup_confirm"))
    assert ctx.db.kv_get("cleanup_last_run") == "123"


async def test_auto_cleanup_disable_is_immediate_and_answers_once(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:set:cleanup_confirm"))
    n = _answers(session)
    await feed(cb_update(ADMIN, "a:set:cleanup_toggle"))
    assert _answers(session) == n + 1
    assert ctx.db.kv_get("cleanup_auto") == "0"
    m = session.of(EditMessageText)[-1]
    assert "Автоочистка: <b>выключена</b>" in m.text and "Включить автоочистку?" not in m.text


async def test_auto_cleanup_toggle_is_admin_only(env):  # noqa: F811
    ctx, feed, session = env
    n = len(session.of(EditMessageText))
    for data in ("a:set:cleanup_toggle", "a:set:cleanup_confirm"):
        await feed(cb_update(OWNER, data))
    assert len(session.of(EditMessageText)) == n
    assert ctx.db.kv_get("cleanup_auto") is None and ctx.db.kv_get("cleanup_last_run") is None


def _enable_auto(ctx, last_run):
    ctx.db.kv_set("cleanup_auto", "1")
    ctx.db.kv_set("cleanup_last_run", str(last_run))


class _Notes:
    def __init__(self):
        self.sent = []

    async def __call__(self, uid, text):
        self.sent.append((uid, text))


DAY = 86400
T0 = int(time.time()) + 60 * DAY  # simulated maintenance after the default inactivity interval


async def test_auto_cleanup_disabled_does_nothing(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="stopped")
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0)
    assert _alive(ctx) == set(ids) and not notes.sent and ctx.db.kv_get("cleanup_last_run") is None


async def test_auto_cleanup_schedule_not_before_24h_then_runs_and_persists(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="stopped")
    keep = seed_bots(ctx, 1, status="running")[-1]
    _enable_auto(ctx, T0)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY - 1)
    assert _alive(ctx) == set(ids) | {keep} and not notes.sent
    assert ctx.db.kv_get("cleanup_last_run") == str(T0)
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert _alive(ctx) == {keep}
    assert ctx.db.kv_get("cleanup_last_run") == str(T0 + DAY)
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='auto_cleanup'") == 1
    # сразу после запуска повторного запуска нет
    more = seed_bots(ctx, 1, status="stopped")[-1]
    await maybe_cleanup(ctx, notes, now=T0 + DAY + 600)
    assert more in _alive(ctx)


async def test_auto_cleanup_without_last_run_waits_a_day(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 2, status="stopped")
    ctx.db.kv_set("cleanup_auto", "1")
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0)
    assert _alive(ctx) == set(ids) and ctx.db.kv_get("cleanup_last_run") == str(T0) and not notes.sent


async def test_auto_cleanup_deletes_only_candidates_and_reports_to_admins(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 5, status="stopped")
    _mk_users(ctx, ids[2], 5)            # много пользователей
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=100 WHERE id=?", (ids[3],))  # есть хостинг
    running = seed_bots(ctx, 1, status="running")[-1]
    _enable_auto(ctx, T0)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert _alive(ctx) == {ids[2], ids[3], running}
    assert {uid for uid, _ in notes.sent} == set(ctx.cfg.admin_ids)
    text = notes.sent[0][1]
    assert "удалено 3" in text and all(f"ID {ids[i]} " in text for i in (0, 1, 4))
    assert "не удалось" not in text.lower()


async def test_auto_cleanup_report_includes_failures(env, monkeypatch):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="error")
    _enable_auto(ctx, T0)
    real = ctx.delete_bot

    async def flaky(bot_id):
        if bot_id == ids[1]:
            raise RuntimeError("boom")
        await real(bot_id)

    monkeypatch.setattr(ctx, "delete_bot", flaky)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert _alive(ctx) == {ids[1]}
    text = notes.sent[0][1]
    assert "удалено 2, не удалось 1" in text and f"Не удалось: {ids[1]}" in text
    assert ctx.db.kv_get("cleanup_last_run") == str(T0 + DAY)
    assert "ok=2 failed=1" in ctx.db.scalar("SELECT detail FROM admin_actions WHERE action='auto_cleanup'")


async def test_auto_cleanup_all_failed_still_reports_and_persists(env, monkeypatch):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 2, status="stopped")

    async def broken(bot_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(ctx, "delete_bot", broken)
    _enable_auto(ctx, T0)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert _alive(ctx) == set(ids)
    assert "удалено 0, не удалось 2" in notes.sent[0][1]
    assert ctx.db.kv_get("cleanup_last_run") == str(T0 + DAY)


async def test_auto_cleanup_caps_at_20_per_run(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 25, status="stopped")
    _enable_auto(ctx, T0)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert len(_alive(ctx)) == 5
    assert _alive(ctx) == set(ids[:5])  # новые id удаляются первыми, как в ручной очистке
    text = notes.sent[0][1]
    assert "удалено 20" in text and "Всего кандидатов 25" in text and "и ещё 5" in text
    await maybe_cleanup(ctx, notes, now=T0 + 2 * DAY + 1)
    assert _alive(ctx) == set()


async def test_auto_cleanup_no_candidates_no_report_but_persists(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    seed_bots(ctx, 2, status="running")
    _enable_auto(ctx, T0)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert not notes.sent and ctx.db.kv_get("cleanup_last_run") == str(T0 + DAY)
    assert not ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='auto_cleanup'")


async def test_auto_cleanup_reads_max_users_through_validated_setting(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="stopped")
    _mk_users(ctx, ids[0], 0)
    _mk_users(ctx, ids[1], 1)
    _mk_users(ctx, ids[2], 3)
    ctx.db.kv_set("cleanup_max_users", "abc")   # битое значение: берётся по умолчанию 1
    _enable_auto(ctx, T0)
    notes = _Notes()
    await maybe_cleanup(ctx, notes, now=T0 + DAY)
    assert _alive(ctx) == {ids[2]}


async def test_auto_cleanup_never_raises(env, monkeypatch):  # noqa: F811
    import creator.billing as billing
    ctx, feed, session = env
    ids = seed_bots(ctx, 2, status="stopped")
    _enable_auto(ctx, T0)

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(billing, "_cleanup_candidates", boom)
    await billing.maybe_cleanup(ctx, _Notes(), now=T0 + DAY)   # не падает
    assert _alive(ctx) == set(ids)

    monkeypatch.undo()
    _enable_auto(ctx, T0)

    async def bad_notify(uid, text):
        raise RuntimeError("tg down")

    await billing.maybe_cleanup(ctx, bad_notify, now=T0 + DAY)   # сбой отчёта не ломает и не откатывает запуск
    assert _alive(ctx) == set() and ctx.db.kv_get("cleanup_last_run") == str(T0 + DAY)


async def test_billing_loop_calls_cleanup_even_if_charge_fails(env, monkeypatch):  # noqa: F811
    import creator.billing as billing
    ctx, feed, session = env
    calls = []

    async def bad_charge(ctx_, notify):
        raise RuntimeError("charge failed")

    async def fake_cleanup(ctx_, notify, now=None):
        calls.append(1)

    async def stop_sleep(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(billing, "charge_once", bad_charge)
    monkeypatch.setattr(billing, "maybe_cleanup", fake_cleanup)
    monkeypatch.setattr(billing.asyncio, "sleep", stop_sleep)
    try:
        await billing.billing_loop(ctx, _Notes())
    except KeyboardInterrupt:
        pass
    assert calls == [1]


async def test_attention_filter_and_bounded_child_reads(env, monkeypatch):  # noqa: F811
    from creator.handlers import admin

    ctx, feed, session = env
    errors = seed_bots(ctx, 515, status="error")
    stopped = seed_bots(ctx, 1, status="stopped")[-1]
    reads = []

    def count_users(path):
        reads.append(path)
        return 2

    monkeypatch.setattr(admin, "child_users_for_card", count_users)
    await feed(cb_update(ADMIN, "a:attention"))
    m = session.of(EditMessageText)[-1]
    assert "Ботов: 516" in m.text and "ошибки: 515" in m.text
    assert len(reads) == 10
    await feed(cb_update(ADMIN, "a:attention:0:stopped"))
    m = session.of(EditMessageText)[-1]
    assert _attention_ids(m) == [f"a:bot:{stopped}"]
    assert "Ботов: 1 · фильтр: Остановлены" in m.text and len(reads) == 11
    await feed(cb_update(ADMIN, "a:attention:51:error"))
    m = session.of(EditMessageText)[-1]
    assert _attention_ids(m) == [f"a:bot:{i}" for i in errors[:5][::-1]]
    assert len(reads) == 16
    assert "a:attention:50:error" in [d for _, d in inline(m)]


async def test_new_admin_reports_are_read_only_and_linked(env):  # noqa: F811
    ctx, feed, session = env
    # Registration is outside the read-only report operation.
    await feed(msg_update(ADMIN, "/start"))
    ctx.db.upsert_user(OWNER, None, "Owner")
    ctx.db.register_payment("fake", OWNER, 12345, "topup:12345")
    bot_id = seed_bots(ctx, 1)[-1]
    ctx.db.boostly_apply(bot_id, OWNER, 0)
    before = snapshot(ctx)
    await feed(cb_update(ADMIN, "a:g:fin"))
    assert "a:economy:7" in [d for _, d in inline(session.of(EditMessageText)[-1])]
    await feed(cb_update(ADMIN, "a:economy:7"))
    m = session.of(EditMessageText)[-1]
    assert "123,45 ₽" in m.text and "не чистая прибыль" in m.text
    assert "a:monetization:7" in [d for _, d in inline(m)]
    await feed(cb_update(ADMIN, "a:monetization:30"))
    m = session.of(EditMessageText)[-1]
    assert all(name in m.text for name in ("TGrass", "PiarFlow", "MGRAM"))
    assert "<b>Boostly</b> · ожидают" not in m.text
    assert "не баланс провайдера" in m.text
    assert "a:economy:30" in [d for _, d in inline(m)]
    assert snapshot(ctx) == before


async def test_new_admin_reports_deny_non_admin_and_invalid_requests(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(ADMIN, "/start"))
    session.clear()
    before = snapshot(ctx)
    for callback in ("a:economy:7", "a:monetization:30", "a:attention:0:error", "a:prices:boostly"):
        await feed(cb_update(OWNER, callback))
    assert not session.of(EditMessageText)
    for callback in ("a:economy:9", "a:monetization:7:extra", "a:attention:1:invalid"):
        await feed(cb_update(ADMIN, callback))
        assert session.of(AnswerCallbackQuery)[-1].text == "Кнопка устарела"
    assert not session.of(EditMessageText)
    ctx.cfg.admin_ids.discard(ADMIN)
    await feed(cb_update(ADMIN, "a:economy:7"))
    assert not session.of(EditMessageText)
    assert snapshot(ctx) == before


async def test_boostly_price_controls_reuse_existing_price_editor(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    before = snapshot(ctx)
    session.clear()
    await feed(cb_update(ADMIN, "a:prices:boostly"))
    assert not session.of(EditMessageText)
    await feed(cb_update(ADMIN, "a:price:BOOSTLY_REWARD"))
    assert not session.of(EditMessageText)
    assert snapshot(ctx) == before


async def test_boostly_review_admin_only_and_read_only(env):  # noqa: F811
    from creator.boostly_rewards import observe

    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(ADMIN, "/start"))
    observe(ctx.db, 777, "<fake-task>", 50, ts=100)
    before = snapshot(ctx)
    session.clear()
    await feed(cb_update(OWNER, "a:blreview:0"))
    assert not any("Архив начислений Boostly" in text for text in session.texts())
    await feed(cb_update(ADMIN, "a:blreview:0"))
    text = session.texts()[-1]
    assert "Архив начислений Boostly" in text and "нет записи выдачи" in text
    assert "&lt;fake-task&gt;" in text and "<fake-task>" not in text
    assert snapshot(ctx) == before
    ctx.cfg.admin_ids.discard(ADMIN)
    session.clear()
    await feed(cb_update(ADMIN, "a:blreview:0"))
    assert not any("Архив начислений Boostly" in text for text in session.texts())


async def test_cash_reconciliation_preview_confirm_and_replay(env):  # noqa: F811
    from creator.finance_center import cash_report, current_month

    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    await feed(msg_update(OWNER, "/start"))
    month = current_month()
    await feed(cb_update(ADMIN, "a:g:fin"))
    assert {"a:cash", "a:g:reports"} <= {value for _, value in inline(session.of(EditMessageText)[-1])}
    await feed(cb_update(ADMIN,"a:g:reports"))
    assert "a:netfin" in {value for _, value in inline(session.of(EditMessageText)[-1])}
    await feed(cb_update(ADMIN, "a:cash"))
    assert "Заполнено: 0/10" in session.texts()[-1]
    before_balances = ctx.db.all("SELECT id,balance FROM users ORDER BY id")
    await feed(cb_update(ADMIN, f"a:cash:edit:{month}:tgrass"))
    await feed(msg_update(ADMIN, "-20"))
    assert "неотрицательную" in session.texts()[-1]
    await feed(msg_update(ADMIN, "12,34"))
    confirmation = next(value for _, value in inline(session.of(SendMessage)[-1]) if value.startswith("a:cash:confirm:"))
    assert cash_report(ctx.db, month).entries["tgrass"].amount is None
    await feed(cb_update(OWNER, confirmation))
    assert cash_report(ctx.db, month).entries["tgrass"].amount is None
    await feed(cb_update(ADMIN, confirmation))
    await feed(cb_update(ADMIN, confirmation))
    assert cash_report(ctx.db, month).entries["tgrass"].amount == 1234
    assert ctx.db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 1
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='finance_cash'") == 1
    assert [tuple(r) for r in ctx.db.all("SELECT id,balance FROM users ORDER BY id")] == [tuple(r) for r in before_balances]
    await feed(cb_update(ADMIN, f"a:cash:history:{month}:0"))
    assert "История сверки" in session.texts()[-1]
    assert "12,34 ₽" in session.texts()[-1]


async def test_cash_financial_role_and_stale_confirmation(env):  # noqa: F811
    from creator.finance_center import cash_report, current_month, save_cash_entry

    ctx, feed, session = env
    month = current_month()
    await feed(msg_update(ADMIN, "/start"))
    await feed(cb_update(ADMIN, f"a:cash:edit:{month}:boostly"))
    await feed(msg_update(ADMIN, "42"))
    confirmation = next(value for _, value in inline(session.of(SendMessage)[-1]) if value.startswith("a:cash:confirm:"))
    ctx.cfg.admin_ids.add(OWNER)  # two admins without designated approver: read-only
    await feed(cb_update(ADMIN, confirmation))
    assert cash_report(ctx.db, month).entries["boostly"].amount is None
    await feed(cb_update(OWNER, "a:cash"))
    assert not any(value.startswith("a:cash:fields:") for _, value in inline(session.of(EditMessageText)[-1]))
    ctx.cfg.withdraw_approver_id = ADMIN
    save_cash_entry(ctx.db, month, "boostly", 123, admin_id=ADMIN, expected_revision=0)
    await feed(cb_update(ADMIN, confirmation))
    assert cash_report(ctx.db, month).entries["boostly"].amount == 123
    assert ctx.db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 1
    assert "уже изменил" in session.of(AnswerCallbackQuery)[-1].text


async def test_network_reconciliation_scope_and_private_access(env):  # noqa: F811
    from creator.finance_center import current_month

    ctx, feed, session = env
    bot_id = seed_bots(ctx, 1)[0]
    month = current_month()
    await feed(msg_update(ADMIN, "/start"))
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(ADMIN, f"a:bot:{bot_id}"))
    callback = f"a:netfin:{month}:{bot_id}"
    assert callback in [value for _, value in inline(session.of(EditMessageText)[-1])]
    await feed(cb_update(ADMIN, callback))
    assert f"Бот ID {bot_id}, все исторические владельцы" in session.texts()[-1]
    assert "MGRAM: зачтено в дочерней БД — нет данных" in session.texts()[-1]
    before = snapshot(ctx)
    session.clear()
    await feed(cb_update(OWNER, callback))
    await feed(cb_update(OWNER, "a:cash"))
    upd = cb_update(ADMIN, callback).model_dump(by_alias=True, exclude_none=True)
    upd["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    from aiogram.types import Update

    await feed(Update.model_validate(upd))
    assert not any("Сверка" in text for text in session.texts())
    assert snapshot(ctx) == before


async def test_finance_obligations_dashboard_and_current_approver(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    await feed(msg_update(OWNER, "/start"))
    ctx.db.change_balance(OWNER, 43210, "topup")
    before = snapshot(ctx)
    await feed(cb_update(ADMIN, "a:g:fin"))
    assert {"a:obligations", "a:g:reports"} <= {value for _, value in inline(session.of(EditMessageText)[-1])}
    await feed(cb_update(ADMIN,"a:g:reports"))
    assert "a:evidence" in {value for _, value in inline(session.of(EditMessageText)[-1])}
    await feed(cb_update(ADMIN, "a:obligations"))
    text = session.texts()[-1]
    assert "Обязательства и контроль" in text and "432,10 ₽" in text and "Покрытие реальными деньгами не проверяется" in text
    assert "a:wd:0" in {value for _, value in inline(session.of(EditMessageText)[-1])}
    ctx.cfg.admin_ids.add(OWNER)
    await feed(cb_update(ADMIN, "a:obligations"))
    assert "a:wd:0" not in {value for _, value in inline(session.of(EditMessageText)[-1])}
    assert snapshot(ctx) == before


async def test_finance_evidence_navigation_comparison_and_audit_filter(env):  # noqa: F811
    from creator.finance_center import current_month, save_cash_entry
    from creator.finance_evidence import import_entries, parse_csv

    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    month = current_month()
    save_cash_entry(ctx.db, month, "boostly", 1000, admin_id=ADMIN, expected_revision=0)
    raw = ("entry_id,revision,source,day,category,amount_kop\n"
           f"synthetic-private-reference,1,bank,{month}-01,boostly,1250\n").encode()
    with ctx.db.tx() as c:
        import_entries(c, parse_csv(raw), actor_id=ADMIN, apply=True)
    ctx.db.log_admin(ADMIN, "ban", target="fake")
    before = snapshot(ctx)
    await feed(cb_update(ADMIN, f"a:cash:{month}"))
    assert f"a:evidence:{month}" in {value for _, value in inline(session.of(EditMessageText)[-1])}
    await feed(cb_update(ADMIN, f"a:evidence:{month}"))
    text = session.texts()[-1]
    assert "Сравнение с выписками" in text and "12,50 ₽" in text and "+2,50 ₽" in text
    assert "Расхождения в сопоставленных статьях: 1" in text and "synthetic-private-reference" not in text
    await feed(cb_update(ADMIN, "a:alog:0:finance"))
    text = session.texts()[-1]
    assert "всего 2" in text and "finance_import" in text and "finance_cash" in text and " · ban · " not in text
    assert snapshot(ctx) == before


async def test_finance_stage1c_access_and_invalid_period(env):  # noqa: F811
    from aiogram.types import Update

    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/start"))
    await feed(msg_update(OWNER, "/start"))
    before = snapshot(ctx)
    session.clear()
    for callback in ("a:evidence", "a:obligations"):
        await feed(cb_update(OWNER, callback))
        update = cb_update(ADMIN, callback).model_dump(by_alias=True, exclude_none=True)
        update["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
        await feed(Update.model_validate(update))
    assert not any("Сравнение с выписками" in t or "Обязательства и контроль" in t for t in session.texts())
    await feed(cb_update(ADMIN, "a:evidence:9999-12"))
    assert session.of(AnswerCallbackQuery)[-1].show_alert
    ctx.cfg.admin_ids.discard(ADMIN)
    session.clear()
    await feed(cb_update(ADMIN, "a:obligations"))
    await feed(cb_update(ADMIN, "a:evidence"))
    assert not any("Сравнение с выписками" in t or "Обязательства и контроль" in t for t in session.texts())
    assert snapshot(ctx) == before
