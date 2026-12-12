"""Economics in the real dispatcher with the existing fake Telegram session."""
from __future__ import annotations

import time

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendInvoice, SendMessage
from aiogram.types import Update

from creator.app import build_dispatcher
from creator.config import Config
from creator.db import DB
from creator.finance_center import CASH_CATEGORIES, current_month, save_cash_entry, shift_month
from creator.services import Ctx
from creator.staff_access import ALL, save_grant
from creator.states import Admin, Economics
from creator.supervisor import Supervisor
from tests.conftest import cb_update, msg_update

ADMIN = 777
OWNER = 100
STAFF = 200


@pytest.fixture
async def economic_env(tmp_path, bot, session):
    cfg = Config(data_dir=tmp_path, admin_ids={ADMIN})
    db = DB(cfg.db_path)
    ctx = Ctx(db=db, cfg=cfg, sup=Supervisor(db, cfg))
    dp = build_dispatcher(ctx)
    for uid in (ADMIN, OWNER, STAFF):
        db.upsert_user(uid, None, "Fixture")
    state = dp.fsm.get_context(bot=bot, chat_id=ADMIN, user_id=ADMIN)

    async def feed(update):
        await dp.feed_update(bot, update)

    yield ctx, feed, session, state
    await dp.storage.close()
    db.close()


def last(session):
    return [req for req in session.requests if isinstance(req, (EditMessageText, SendMessage))][-1]


def paths(session):
    return {b.callback_data for row in last(session).reply_markup.inline_keyboard for b in row if b.callback_data}


@pytest.mark.parametrize("section", ["fin", "integ"])
async def test_navigation_and_home(economic_env, section):
    ctx, feed, session, state = economic_env
    await feed(cb_update(ADMIN, f"a:g:{section}"))
    assert "eco:home" in paths(session)
    await feed(cb_update(ADMIN, "eco:home"))
    assert "Экономика креатора · 4B" in last(session).text
    month = shift_month(current_month(), -1)
    assert {f"eco:month:{month}", f"eco:boostly:{month}", "eco:input:hosting", "eco:input:withdrawal",
            "eco:net", "a:main"} <= paths(session)
    assert await state.get_state() is None
    assert ctx.price("HOSTING_DAY_PRICE") == 450


async def test_hosting_current_comparison_and_no_mutation(economic_env):
    ctx, feed, session, state = economic_env
    before = ctx.db.conn.total_changes
    await feed(cb_update(ADMIN, "eco:input:hosting"))
    assert await state.get_state() == Economics.scenario.state
    await feed(msg_update(ADMIN, "100; 30; 5; 0,50; 5000"))
    assert "8 500 ₽" in last(session).text
    assert "При действующем тарифе 4,50 ₽: 7 000 ₽" in last(session).text
    assert "a:price:HOSTING_DAY_PRICE" in paths(session)
    assert ctx.db.conn.total_changes == before and not session.of(SendInvoice)
    assert await state.get_state() is None


@pytest.mark.parametrize("network", ["tgrass", "piarflow", "boostly", "mgram"])
async def test_network_scenarios(economic_env, network):
    ctx, feed, session, state = economic_env
    await feed(cb_update(ADMIN, "eco:net"))
    assert f"eco:input:{network}" in paths(session)
    before = ctx.db.conn.total_changes
    await feed(cb_update(ADMIN, f"eco:input:{network}"))
    await feed(msg_update(ADMIN, "1000; 1,20; 0,90; 0,10; 15"))
    assert "Остаток на задание: <b>0,02 ₽</b>" in last(session).text
    assert "Максимальная безубыточная награда: 0,92 ₽" in last(session).text
    assert (f"a:price:{network.upper()}_REWARD" in paths(session)) == (network != "mgram")
    assert ("При действующей награде" in last(session).text) == (network != "mgram")
    assert await state.get_state() is None and ctx.db.conn.total_changes == before


async def test_withdrawal_scenario_not_a_request(economic_env):
    ctx, feed, session, state = economic_env
    before = ctx.db.conn.total_changes
    await feed(cb_update(ADMIN, "eco:input:withdrawal"))
    await feed(msg_update(ADMIN, "1000; 5; 30"))
    assert "Удержано: 50 ₽ · клиенту: 950 ₽" in last(session).text
    assert "Минимальная комиссия для покрытия расходов: 3%" in last(session).text
    assert "a:price:WITHDRAW_FEE_PERCENT" in paths(session)
    assert ctx.db.conn.total_changes == before and await state.get_state() is None
    assert ctx.db.scalar("SELECT COUNT(*) FROM withdrawal_requests") == 0


async def test_impossible_withdrawal_warns(economic_env):
    _, feed, session, _ = economic_env
    await feed(cb_update(ADMIN, "eco:input:withdrawal"))
    await feed(msg_update(ADMIN, "1; 100; 1"))
    assert "заявка невозможна" in last(session).text and "ниже действующего минимума" in last(session).text


async def test_invalid_input_retains_form_and_no_echo(economic_env):
    _, feed, session, state = economic_env
    await feed(cb_update(ADMIN, "eco:input:hosting"))
    await feed(msg_update(ADMIN, "<b>secret-test-value</b>"))
    assert "Проверьте" in last(session).text and "secret-test-value" not in last(session).text
    assert await state.get_state() == Economics.scenario.state
    await feed(cb_update(ADMIN, "eco:home"))
    assert await state.get_state() is None


async def test_expired_input_clears_form(economic_env):
    _, feed, session, state = economic_env
    await feed(cb_update(ADMIN, "eco:input:hosting"))
    await state.update_data(issued=int(time.time()) - 3600)
    await feed(msg_update(ADMIN, "100; 30; 5; 0,50; 5000"))
    assert "устарел" in last(session).text and await state.get_state() is None


async def test_active_financial_form_not_overwritten(economic_env):
    _, feed, session, state = economic_env
    await state.set_state(Admin.cash_input)
    await state.set_data({"key": "tgrass"})
    await feed(cb_update(ADMIN, "eco:input:hosting"))
    assert await state.get_state() == Admin.cash_input.state and await state.get_data() == {"key": "tgrass"}
    assert "текущую настройку" in session.of(AnswerCallbackQuery)[-1].text


async def test_revoked_admin_cannot_calculate(economic_env):
    ctx, feed, session, state = economic_env
    await feed(cb_update(ADMIN, "eco:input:hosting"))
    ctx.cfg.admin_ids.remove(ADMIN)
    session.clear()
    await feed(msg_update(ADMIN, "100; 30; 5; 0,50; 5000"))
    assert not session.of(SendMessage) and await state.get_state() == Economics.scenario.state


@pytest.mark.parametrize("path", ["eco:home", "eco:input:hosting", "eco:net", "eco:month:2026-01", "eco:boostly:2026-01"])
async def test_private_full_admin_only(economic_env, path):
    ctx, feed, session, _ = economic_env
    save_grant(ctx.db, ctx.cfg, ADMIN, STAFF, ALL, 0, None)
    for uid in (OWNER, STAFF):
        await feed(cb_update(uid, path))
    raw = cb_update(ADMIN, path).model_dump(exclude_none=True)
    raw["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "Fixture"}
    await feed(Update.model_validate(raw))
    assert not session.of(EditMessageText) and not session.of(SendMessage)
    assert all(req.show_alert for req in session.of(AnswerCallbackQuery))


async def test_month_unknown_and_full_attestation(economic_env):
    ctx, feed, session, _ = economic_env
    month = shift_month(current_month(), -1)
    await feed(cb_update(ADMIN, f"eco:month:{month}"))
    assert "Итог не рассчитан" in last(session).text
    assert "поступления: нет данных" in last(session).text
    for category in CASH_CATEGORIES:
        save_cash_entry(ctx.db, month, category, {"tgrass": 10000, "operations": 3000}.get(category, 0),
                        admin_id=ADMIN, expected_revision=0)
    before = ctx.db.conn.total_changes
    await feed(cb_update(ADMIN, f"eco:month:{month}"))
    assert "Денежный поток: <b>70 ₽</b>" in last(session).text
    assert {f"a:cash:{month}", f"a:evidence:{month}", f"eco:boostly:{month}"} <= paths(session)
    assert ctx.db.conn.total_changes == before
    await feed(cb_update(ADMIN, f"eco:boostly:{month}"))
    assert "Нет сопоставленных операций" in last(session).text
    assert f"eco:month:{month}" in paths(session)


@pytest.mark.parametrize("path", ["eco:month:9999-01", "eco:input:invalid", "eco:fake"])
async def test_invalid_callbacks(economic_env, path):
    _, feed, session, state = economic_env
    await feed(cb_update(ADMIN, path))
    assert not session.of(EditMessageText)
    assert session.of(AnswerCallbackQuery)[-1].show_alert and await state.get_state() is None
