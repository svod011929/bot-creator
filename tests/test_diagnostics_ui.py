"""Dispatcher regressions for private operational diagnostics and navigation."""
from __future__ import annotations

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import diagnostics as diag
from creator.staff_access import ALL, save_grant
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, OWNER, TOKEN, env  # noqa: F401

STAFF = 810
SECRET = "fixture_secret_not_for_diagnostics_ui"


def latest(session):
    return next(m for m in reversed(session.requests) if isinstance(m, (SendMessage, EditMessageText)))


def paths(session):
    return [b.callback_data for row in latest(session).reply_markup.inline_keyboard for b in row if b.callback_data]


def seed(ctx, index=0, **fields):
    ctx.db.upsert_user(OWNER, None, "Fixture")
    did = ctx.db.create_draft(OWNER, "clicker", f"{TOKEN}{index}", f"fixture{index}_bot", "Fixture")
    bid = ctx.db.materialize_draft(did, 1000)
    ctx.db.update_bot(bid, **fields)
    return bid


async def test_panel_diagnostics_and_old_navigation(env):  # noqa: F811
    ctx, feed, session = env
    seed(ctx, desired=1, status="running", last_error=SECRET)
    await feed(msg_update(ADMIN, "/admin"))
    assert "Админ-панель" in latest(session).text
    assert {"a:g:clients","a:g:bots","a:g:more","a:g:integ"} <= set(paths(session))
    assert "ждут запуска: 1" in latest(session).text
    await feed(cb_update(ADMIN,"a:g:more"))
    assert {"a:g:system","a:staff:0"} <= set(paths(session))
    await feed(cb_update(ADMIN, "a:diag"))
    assert "Центр диагностики" in latest(session).text
    assert "a:diag:jobs" in paths(session) and "a:diag:providers" in paths(session)
    assert "a:diag:fleet" in paths(session) and "a:diag:queue:0" in paths(session)
    await feed(cb_update(ADMIN, "a:g:system"))
    assert "a:diag" in paths(session) and "a:stats" in paths(session)
    await feed(cb_update(ADMIN, "a:g:maintenance"))
    assert "a:cleanup" in paths(session)
    await feed(cb_update(ADMIN, "a:g:integ"))
    assert "a:g:providers" in paths(session)
    await feed(cb_update(ADMIN, "a:g:providers"))
    assert "a:diag:providers" in paths(session)
    assert all(SECRET not in text for text in session.texts())


async def test_fleet_and_queue_page_no_side_effects(env):  # noqa: F811
    ctx, feed, session = env
    bids = [seed(ctx, i, status="running", desired=1) for i in range(10)]
    ctx.db.enqueue_runtime(SECRET, bids[0], "start")
    before = [dict(ctx.db.bot(bid)) for bid in bids]
    await feed(cb_update(ADMIN, "a:diag:fleet"))
    assert "Желаемый запуск: 10" in latest(session).text
    await feed(cb_update(ADMIN, "a:diag:fleet:missing:0"))
    assert f"a:bot:{bids[0]}" in paths(session)
    assert "a:diag:fleet:missing:1" in paths(session)
    await feed(cb_update(ADMIN, "a:diag:fleet:missing:999"))
    assert f"a:bot:{bids[-1]}" in paths(session)
    assert "Страница 2/2" in latest(session).text
    await feed(cb_update(ADMIN, "a:diag:queue:0"))
    assert "Ожидают: 1" in latest(session).text and SECRET not in latest(session).text
    assert diag.runtime_queue(ctx.db).pending == 1
    assert [dict(ctx.db.bot(bid)) for bid in bids] == before
    assert not ctx.sup.live_bot_ids()


async def test_jobs_and_providers_distinguish_unknown_from_success(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.mgram_hub_api_key = SECRET
    await feed(cb_update(ADMIN, "a:diag:jobs"))
    assert "нет наблюдений" in latest(session).text
    with ctx.ops.cycle("billing") as tick:
        tick.fail()
    await feed(cb_update(ADMIN, "a:diag:jobs"))
    assert "ошибки в цикле" in latest(session).text
    ctx.ops.provider_result("mgram", "error")
    await feed(cb_update(ADMIN, "a:diag:providers"))
    assert "хаб заданий: задан" in latest(session).text
    assert "ошибка вызова/обработки" in latest(session).text
    assert "нет наблюдений" in latest(session).text
    assert SECRET not in latest(session).text and SECRET[-4:] not in latest(session).text


async def test_alert_settings_audit_and_idempotence(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:diag:alerts"))
    assert "выключены" in latest(session).text and "a:diag:alerts:on" in paths(session)
    await feed(cb_update(ADMIN, "a:diag:alerts:on"))
    await feed(cb_update(ADMIN, "a:diag:alerts:on"))
    assert diag.alert_enabled(ctx.db) and ctx.db.admin_actions_count() == 1
    await feed(cb_update(ADMIN, "a:diag:alerts:off"))
    assert not diag.alert_enabled(ctx.db) and ctx.db.admin_actions_count() == 2
    await feed(cb_update(ADMIN, "a:alog:0:ops"))
    assert "всего 2" in latest(session).text and "ops_alerts" in latest(session).text


@pytest.mark.parametrize("data", ["a:diag", "a:diag:jobs", "a:diag:providers", "a:diag:alerts:on",
                                   "a:diag:fleet:missing:0", "a:diag:queue:0"])
async def test_diagnostics_reject_staff_user_and_nonprivate_callback(env, data):  # noqa: F811
    ctx, feed, session = env
    ctx.db.upsert_user(STAFF, None, "Staff")
    save_grant(ctx.db, ctx.cfg, ADMIN, STAFF, ALL, 0, None)
    for uid in (OWNER, STAFF):
        await feed(cb_update(uid, data))
        assert session.of(AnswerCallbackQuery)[-1].text == "Нет доступа"
    update = cb_update(ADMIN, data).model_dump(by_alias=True, exclude_none=True)
    update["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    await feed(Update.model_validate(update))
    assert not diag.alert_enabled(ctx.db)
    assert ctx.db.admin_actions_count() == 1  # staff grant, no diagnostics action


@pytest.mark.parametrize("data", ["a:diag:queue:-1", "a:diag:fleet:other:0", "a:diag:alerts:2", "a:diag:queue:99999999999"])
async def test_invalid_diagnostic_paths_are_handled(env, data):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, data))
    assert session.of(AnswerCallbackQuery)[-1].text == "Кнопка устарела"
    assert not diag.alert_enabled(ctx.db) and ctx.db.admin_actions_count() == 0
