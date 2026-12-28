"""Ручная регистрация ботов в MGRAM админом: порог 50, права, режимы дохода, пакет, миграция."""
from __future__ import annotations

import sqlite3
import time

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText

from creator import mgram_admin as core
from creator.mgram_factory import MgramError
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401
from tests.test_help_contacts import kb
from tests.test_mgram import _seed_users

OTHER_OWNER = 4242


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(core, "PAUSE", 0)


def add_bot(ctx, users: int, *, owner: int = OWNER, status: str = "running", desired: int = 1,
            username: str | None = None) -> int:
    ts = int(time.time())
    cur = ctx.db.conn.execute(
        "INSERT INTO bots (owner_id, template, token, username, title, status, desired, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (owner, "clicker", f"1:SECRET-{ts}-{users}-{owner}-{status}", username, "t", status, desired, ts))
    bot_id = cur.lastrowid
    ctx.db.conn.commit()
    _seed_users(ctx, bot_id, users)
    return bot_id


class Fake:
    """Подмена Partner API: запоминает вызовы, выдаёт разные bot_id."""

    def __init__(self, monkeypatch, fail_tokens: tuple[str, ...] = ()):
        self.calls: list[dict] = []
        self.fail_tokens = fail_tokens

        async def register(factory, token, owner_id, referrer_id=None):
            self.calls.append({"token": token, "owner_id": owner_id})
            if any(f in token for f in self.fail_tokens):
                raise MgramError("Бот отклонён", code="bad_bot", status=400)
            n = len(self.calls)
            return {"data": {"bot_id": 900 + n, "username": f"mg{n}", "status": "на модерации",
                             "category": "IT", "api_key": f"KEY-{n}-once"}}

        monkeypatch.setattr("creator.mgram_factory.MgramFactory.register_bot", register)


def texts(session):
    return [m.text or "" for m in session.of(EditMessageText)]


def alerts(session):
    return [a.text for a in session.of(AnswerCallbackQuery) if a.text]


async def test_list_shows_only_running_unconnected_bots_from_fifty(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    big = add_bot(ctx, 120, username="big")
    edge = add_bot(ctx, 50, username="edge")
    small = add_bot(ctx, 49, username="small")
    stopped = add_bot(ctx, 300, status="stopped", desired=0)
    taken = add_bot(ctx, 200)
    ctx.db.mgram_save(taken, 1, "x", "ok", "IT")
    await feed(cb_update(ADMIN, "a:mg"))
    screen = session.of(EditMessageText)[-1]
    data = [d for _, d in kb(screen)]
    assert f"a:mg:b:{big}" in data and f"a:mg:b:{edge}" in data
    assert f"a:mg:b:{small}" not in data and f"a:mg:b:{stopped}" not in data and f"a:mg:b:{taken}" not in data
    assert data.index(f"a:mg:b:{big}") < data.index(f"a:mg:b:{edge}")  # по убыванию аудитории
    assert "Работающих ботов: 4 · уже подключено: 1" in screen.text
    assert "мало пользователей: 1" in screen.text


async def test_non_admin_and_not_configured(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    add_bot(ctx, 100)
    await feed(msg_update(OWNER, "/start"))
    session.clear()
    await feed(cb_update(OWNER, "a:mg"))
    assert not any("MGRAM" in t for t in texts(session))
    ctx.cfg.mgram_partner_api_key = ""
    session.clear()
    await feed(cb_update(ADMIN, "a:mg"))
    assert "Ключ MGRAM Partner API не настроен" in texts(session)[-1]


async def test_navigation_link_only_with_partner_key(env):  # noqa: F811
    from creator.admin_navigation import sections
    ctx, feed, session = env
    assert "a:mg" not in {link.data for row in sections()["providers"].rows for link in row}
    assert "a:mg" in {link.data for row in sections(mgram=True)["providers"].rows for link in row}
    assert ctx.cfg.mgram_enabled is False
    ctx.cfg.mgram_partner_api_key = "k"
    await feed(cb_update(ADMIN, "a:g:providers"))
    assert "a:mg" in [d for _, d in kb(session.of(EditMessageText)[-1])]


async def test_single_platform_mode_omits_owner_and_records_admin_source(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch)
    bot_id = add_bot(ctx, 80, username="shop")
    await feed(cb_update(ADMIN, f"a:mg:b:{bot_id}"))
    card = session.of(EditMessageText)[-1]
    assert ("🏦 Доход платформе", f"a:mg:go:{bot_id}:p") in kb(card)
    session.clear()
    await feed(cb_update(ADMIN, f"a:mg:go:{bot_id}:p"))
    assert fake.calls == [{"token": ctx.db.bot(bot_id)["token"], "owner_id": None}]
    done = texts(session)[-1]
    assert "отправлен в MGRAM" in done and "KEY-1-once" in done  # ключ виден админу один раз
    row = ctx.db.mgram_get(bot_id)
    assert (row["source"], row["registered_by"], row["earn_mode"]) == ("admin", ADMIN, "platform")
    assert row["mgram_bot_id"] == 901 and row["api_key_shown"] == 1
    assert "KEY-1-once" not in str(row)
    log = [r for r in ctx.db.admin_actions(20) if r["action"] == "mgram_admin_reg"]
    assert log and log[0]["target"] == str(bot_id) and "SECRET" not in str(dict(log[0])) + "KEY-1"
    # повторное нажатие не создаёт второй запрос
    session.clear()
    await feed(cb_update(ADMIN, f"a:mg:go:{bot_id}:p"))
    assert len(fake.calls) == 1 and "уже подключён" in texts(session)[-1]


async def test_single_owner_mode_sends_owner_id(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch)
    bot_id = add_bot(ctx, 60, owner=OTHER_OWNER)
    await feed(cb_update(ADMIN, f"a:mg:go:{bot_id}:o"))
    assert fake.calls[0]["owner_id"] == OTHER_OWNER
    assert ctx.db.mgram_get(bot_id)["earn_mode"] == "owner"
    assert ctx.db.mgram_get(bot_id)["source"] == "admin"


async def test_threshold_is_rechecked_before_request(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch)
    bot_id = add_bot(ctx, 49)
    await feed(cb_update(ADMIN, f"a:mg:b:{bot_id}"))
    card = session.of(EditMessageText)[-1]
    assert "Нужно минимум 50" in card.text and not any(d.startswith("a:mg:go:") for _, d in kb(card))
    await feed(cb_update(ADMIN, f"a:mg:go:{bot_id}:p"))  # устаревшая/подделанная кнопка
    assert not fake.calls and ctx.db.mgram_get(bot_id) is None
    assert "Нужно минимум 50" in texts(session)[-1]


async def test_stopped_bot_is_refused_even_by_direct_callback(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch)
    bot_id = add_bot(ctx, 500, status="stopped", desired=0)
    await feed(cb_update(ADMIN, f"a:mg:go:{bot_id}:p"))
    assert not fake.calls and "не запущен" in texts(session)[-1]


async def test_api_error_is_reported_and_nothing_saved(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    Fake(monkeypatch, fail_tokens=("SECRET",))
    bot_id = add_bot(ctx, 90)
    await feed(cb_update(ADMIN, f"a:mg:go:{bot_id}:p"))
    assert "не подключён" in texts(session)[-1] and "bad_bot" in texts(session)[-1]
    assert ctx.db.mgram_get(bot_id) is None
    fail = [r for r in ctx.db.admin_actions(20) if r["action"] == "mgram_admin_reg_fail"]
    assert fail and "SECRET" not in str(dict(fail[0]))


async def test_bulk_registers_eligible_without_showing_keys(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch, fail_tokens=("-70-",))
    a, b, bad = add_bot(ctx, 100), add_bot(ctx, 70), add_bot(ctx, 10)
    ok2 = add_bot(ctx, 55, owner=OTHER_OWNER)
    await feed(cb_update(ADMIN, "a:mg:all"))
    confirm = session.of(EditMessageText)[-1]
    p_data = next(d for _, d in kb(confirm) if d.startswith("a:mg:allgo:p:"))
    session.clear()
    await feed(cb_update(ADMIN, p_data))
    final = texts(session)[-1]
    assert "Подключено: 2 · ошибок: 1" in final and f"ID {b}: bad_bot" in final
    assert "KEY-" not in final and all("KEY-" not in t for t in texts(session))
    assert ctx.db.mgram_get(a)["earn_mode"] == "platform" and ctx.db.mgram_get(ok2)
    assert ctx.db.mgram_get(b) is None and ctx.db.mgram_get(bad) is None
    assert all(c["owner_id"] is None for c in fake.calls)
    assert ctx.db.mgram_get(a)["api_key_shown"] == 0


async def test_bulk_confirmation_is_bound_to_list_and_respects_batch_limit(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch)
    monkeypatch.setattr(core, "MAX_BATCH", 2)
    ids = [add_bot(ctx, 100 + i) for i in range(3)]
    await feed(cb_update(ADMIN, "a:mg:all"))
    o_data = next(d for _, d in kb(session.of(EditMessageText)[-1]) if d.startswith("a:mg:allgo:o:"))
    # состав списка меняется (бот остановили) → подтверждение устарело
    ctx.db.update_bot(ids[2], status="stopped", desired=0)
    ctx.db.update_bot(ids[1], status="stopped", desired=0)
    session.clear()
    await feed(cb_update(ADMIN, o_data))
    assert not fake.calls and any("Список изменился" in a for a in alerts(session))
    # актуальное подтверждение: за раз не больше MAX_BATCH
    ctx.db.update_bot(ids[1], status="running", desired=1)
    ctx.db.update_bot(ids[2], status="running", desired=1)
    await feed(cb_update(ADMIN, "a:mg:all"))
    o_data = next(d for _, d in kb(session.of(EditMessageText)[-1]) if d.startswith("a:mg:allgo:o:"))
    session.clear()
    await feed(cb_update(ADMIN, o_data))
    assert len(fake.calls) == 2 and "Осталось подходящих: 1" in texts(session)[-1]
    assert [c["owner_id"] for c in fake.calls] == [OWNER, OWNER]


async def test_bulk_buttons_do_nothing_for_non_admin(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    fake = Fake(monkeypatch)
    add_bot(ctx, 100)
    await feed(cb_update(OWNER, "a:mg:allgo:p:abcdef12"))
    await feed(cb_update(OWNER, "a:mg:go:1:p"))
    assert not fake.calls and ctx.db.scalar("SELECT COUNT(*) FROM mgram_bots") == 0


async def test_owner_screen_for_platform_connection_has_no_cabinet_hint(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_partner_api_key = "k"
    bot_id = add_bot(ctx, 77)
    ctx.db.mgram_save(bot_id, 5, "x", "на модерации", "IT", source="admin", registered_by=ADMIN, earn_mode="platform")
    await feed(cb_update(OWNER, f"b:{bot_id}:mgram"))
    text = texts(session)[-1]
    assert "подключён администратором конструктора" in text
    assert "личном кабинете" not in text and "MGRAM" not in text


def test_migration_adds_columns_to_old_database(tmp_path):
    from creator.db import DB
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE bots (id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, template TEXT NOT NULL,"
                 " token TEXT NOT NULL, username TEXT, title TEXT, status TEXT NOT NULL DEFAULT 'stopped',"
                 " desired INTEGER NOT NULL DEFAULT 0, hosting_balance INTEGER NOT NULL DEFAULT 0, next_charge_at INTEGER,"
                 " vip INTEGER NOT NULL DEFAULT 0, sale_price INTEGER, last_error TEXT, created_at INTEGER NOT NULL,"
                 " deleted INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE mgram_bots (bot_id INTEGER PRIMARY KEY, mgram_bot_id INTEGER, username TEXT, status TEXT,"
                 " category TEXT, api_key_shown INTEGER NOT NULL DEFAULT 0, registered_at INTEGER NOT NULL,"
                 " last_sync_at INTEGER)")
    conn.execute("INSERT INTO bots(owner_id,template,token,created_at) VALUES (1,'clicker','t',1)")
    conn.execute("INSERT INTO mgram_bots(bot_id,mgram_bot_id,registered_at) VALUES (1,9,1)")
    conn.commit()
    conn.close()
    db = DB(path)
    try:
        row = db.mgram_get(1)
        assert (row["source"], row["registered_by"], row["earn_mode"]) == ("owner", None, "owner")
        DB(path).close()  # повторная миграция идемпотентна
    finally:
        db.close()
