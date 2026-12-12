"""Real Dispatcher routes with fake Telegram/provider sessions; no real payments."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import platform_config as p
from creator.staff_access import ALL, save_grant
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, OWNER, TOKEN, env  # noqa: F401
from tests.test_lavepay import lenv  # noqa: F401

OTHER_ADMIN = 778
STAFF = 810


def latest(session):
    return next(m for m in reversed(session.requests) if isinstance(m, (EditMessageText, SendMessage)))


def paths(session):
    return [b.callback_data for r in latest(session).reply_markup.inline_keyboard for b in r if b.callback_data]


def confirm_button(session):
    return next(path for path in paths(session) if path.startswith("cf:confirm:"))


def set_policy(ctx, key, value):
    return p.change(ctx.db, ctx.cfg, ADMIN, key, value, p.get(ctx.db, key).revision)


def seed(ctx, template="clicker"):
    ctx.db.upsert_user(OWNER, None, "Fixture")
    did = ctx.db.create_draft(OWNER, template, TOKEN, "fixture_bot", "Fixture")
    return ctx.db.materialize_draft(did, 1000)


async def test_admin_navigation_preview_commit_undo_and_history(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(ADMIN, "/admin"))
    await feed(cb_update(ADMIN, "a:g:settings"))
    assert "cf:home" in paths(session)
    await feed(cb_update(ADMIN, "cf:home"))
    assert "Центр конфигурации" in latest(session).text
    assert "cf:scope:all" in paths(session)
    assert all(f"cf:scope:{template}" in paths(session) for template in p.TEMPLATES)
    await feed(cb_update(ADMIN, "cf:scope:clicker"))
    await feed(cb_update(ADMIN, "cf:detail:orders.clicker"))
    assert "Цена создания" in latest(session).text and "конфигурация запуска" in latest(session).text
    await feed(cb_update(ADMIN, "cf:edit:orders.clicker:off"))
    assert "Подтвердите изменение" in latest(session).text
    assert ctx.template_on_sale("clicker")
    confirm = confirm_button(session)
    await feed(cb_update(ADMIN, confirm))
    assert not ctx.template_on_sale("clicker") and ctx.template_on_sale("starbot")
    await feed(cb_update(ADMIN, confirm))
    assert p.get(ctx.db, "orders.clicker").revision == 1
    await feed(cb_update(ADMIN, "cf:hist:orders.clicker:0"))
    assert "Версия 1" in latest(session).text
    await feed(cb_update(ADMIN, "cf:edit:orders.clicker:undo"))
    await feed(cb_update(ADMIN, confirm_button(session)))
    assert ctx.template_on_sale("clicker") and p.get(ctx.db, "orders.clicker").revision == 2


async def test_cancel_stale_and_concurrent_admin_confirmation(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "cf:edit:orders.all:off"))
    old = confirm_button(session)
    await feed(cb_update(ADMIN, "cf:detail:orders.all"))
    await feed(cb_update(ADMIN, old))
    assert p.allowed(ctx.db, "orders")
    await feed(cb_update(ADMIN, "cf:edit:orders.all:off"))
    old = confirm_button(session)
    ctx.cfg.admin_ids.add(OTHER_ADMIN)
    await feed(cb_update(OTHER_ADMIN, "cf:edit:orders.all:on"))
    new = confirm_button(session)
    await feed(cb_update(OTHER_ADMIN, new))
    await feed(cb_update(ADMIN, old))
    assert p.get(ctx.db, "orders.all") == p.Setting("orders.all", 1, 1)


async def test_config_private_root_only_even_with_staff_permissions(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.upsert_user(STAFF, None, "Fixture")
    save_grant(ctx.db, ctx.cfg, ADMIN, STAFF, ALL, 0, None)
    await feed(cb_update(ADMIN, "cf:edit:orders.all:off"))
    confirm = confirm_button(session)
    for uid in (OWNER, STAFF):
        for path in ("cf:home", "cf:detail:orders.all", "cf:edit:orders.all:off", confirm):
            await feed(cb_update(uid, path))
            assert session.of(AnswerCallbackQuery)[-1].text == "Нет доступа"
    data = cb_update(ADMIN, confirm).model_dump(by_alias=True, exclude_none=True)
    data["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    await feed(Update.model_validate(data))
    assert p.allowed(ctx.db, "orders")
    ctx.cfg.admin_ids.remove(ADMIN)
    await feed(cb_update(ADMIN, confirm))
    assert p.allowed(ctx.db, "orders")


async def test_all_configuration_screens_bounded_and_no_secrets(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.bot_token = "sensitive-fixture"
    ctx.cfg.tgrass_hub_api_key = "sensitive-fixture"
    ctx.db.kv_set("price:PRICE_CLICKER", "0")
    for key in sorted(p.KEYS):
        await feed(cb_update(ADMIN, f"cf:detail:{key}"))
        message = latest(session)
        assert "sensitive-fixture" not in message.text
        assert len(message.text.encode("utf-16-le")) // 2 < 4096
        assert all(len(path.encode()) <= 64 for path in paths(session))
    await feed(cb_update(ADMIN, "cf:detail:orders.clicker"))
    assert "Цена создания: 0 ₽ · БД" in latest(session).text


async def test_pause_blocks_stale_template_wizard_and_balance_order(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, "tpl:clicker"))
    set_policy(ctx, "orders.clicker", 0)
    await feed(msg_update(OWNER, TOKEN))
    assert ctx.db.scalar("SELECT COUNT(*) FROM drafts") == 0
    await feed(msg_update(OWNER, "🔨 Создать бота"))
    assert "tpl:clicker" not in paths(session) and "tpl:starbot" in paths(session)
    await feed(cb_update(OWNER, "tpl:clicker"))
    assert "недоступен" in session.of(AnswerCallbackQuery)[-1].text
    did = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
    ctx.db.change_balance(OWNER, 100000, "topup", "fixture")
    before = ctx.db.user(OWNER)["balance"]
    assert ctx.expected_amount(OWNER, f"create:{did}")[0] is None
    await feed(cb_update(OWNER, f"bal:create:{did}"))
    assert ctx.db.user(OWNER)["balance"] == before
    assert ctx.db.draft(did)["used"] == 0 and not ctx.db.user_bots(OWNER)
    set_policy(ctx, "orders.all", 0)
    await feed(msg_update(OWNER, "🔨 Создать бота"))
    assert "Новые заказы временно недоступны" in latest(session).text
    assert paths(session) == ["create", "home:main"]


async def test_preexisting_invoice_honoured_after_pause(lenv):  # noqa: F811
    ctx, _, _, fake, _ = lenv
    draft = ctx.db.create_draft(OWNER, "clicker", TOKEN, "fixture_bot", "Fixture")
    row = await ctx.lave.create(OWNER, f"create:{draft}", "Fixture order")
    set_policy(ctx, "orders.all", 0)
    calls = len(fake.calls)
    with pytest.raises(ValueError):
        await ctx.lave.create(OWNER, f"create:{draft}", "Fixture order")
    assert len(fake.calls) == calls
    fake.pay(row["invoice_id"])
    await ctx.lave.check(row["id"])
    assert ctx.db.lave_get(row["id"])["status"] == "paid"
    assert ctx.db.draft(draft)["used"] == 1 and len(ctx.db.user_bots(OWNER)) == 1
    await ctx.lave.check(row["id"])
    assert len(ctx.db.user_bots(OWNER)) == 1


@pytest.mark.parametrize("feature,action,lookup", [("tgrass", "tgapply", "tgrass"),
    ("tgrass", "tgmod:factory", "tgrass"), ("piarflow", "pfapply", "pf"),
    ("piarflow", "pfmod:relay", "pf"), ("boostly", "blapply", "boostly")])
async def test_old_network_application_buttons_respect_pause(env, feature, action, lookup):  # noqa: F811
    ctx, feed, session = env
    bid = seed(ctx)

    def forbidden(*args):
        raise AssertionError("Paused application must not call provider")

    ctx.tgrass = ctx.piarflow = SimpleNamespace(users=forbidden, min_users=forbidden)
    set_policy(ctx, f"{feature}.clicker", 0)
    await feed(cb_update(OWNER, f"b:{bid}:{action}"))
    assert p.PAUSED in session.of(AnswerCallbackQuery)[-1].text
    assert getattr(ctx.db, lookup)(bid) is None


async def test_mgram_registration_pause_before_factory(env, monkeypatch):  # noqa: F811
    from creator.handlers import mgram
    ctx, feed, session = env
    bid = seed(ctx)
    set_policy(ctx, "mgram.all", 0)

    def forbidden(*args):
        raise AssertionError("Paused registration must not construct factory")

    monkeypatch.setattr(mgram, "_factory", forbidden)
    await feed(cb_update(OWNER, f"b:{bid}:mgram_reg"))
    assert p.PAUSED in session.of(AnswerCallbackQuery)[-1].text
    assert ctx.db.mgram_get(bid) is None


async def test_idea_pause_rechecks_open_form_and_preserves_votes(env):  # noqa: F811
    ctx, feed, session = env
    await feed(msg_update(OWNER, "/start"))
    iid = ctx.db.idea_add(OWNER, "Fixture existing idea")
    await feed(cb_update(OWNER, "ideas:new"))
    set_policy(ctx, "ideas.all", 0)
    await feed(msg_update(OWNER, "This new idea should be blocked"))
    assert p.IDEAS_PAUSED in latest(session).text and ctx.db.scalar("SELECT COUNT(*) FROM ideas") == 1
    await feed(cb_update(OWNER, "ideas"))
    assert "ideas:new" not in paths(session) and f"ideas:vote:{iid}" in paths(session)
    await feed(cb_update(OWNER, "ideas:new"))
    assert p.IDEAS_PAUSED in session.of(AnswerCallbackQuery)[-1].text


async def test_mgram_rechecks_policy_after_telegram_ack(env, monkeypatch):  # noqa: F811
    from creator.handlers import mgram
    ctx, feed, session = env
    bid = seed(ctx)
    factory = SimpleNamespace(enabled=True, register_bot=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(mgram, "_factory", lambda ctx: factory)
    monkeypatch.setattr(mgram, "_users", lambda ctx, bid: 100)
    original = session.make_request

    async def request(bot, method, timeout=None):
        if isinstance(method, AnswerCallbackQuery) and method.text == "Подключаю…":
            set_policy(ctx, "mgram.all", 0)
        return await original(bot, method, timeout)

    monkeypatch.setattr(session, "make_request", request)
    await feed(cb_update(OWNER, f"b:{bid}:mgram_reg"))
    factory.register_bot.assert_not_called()
    factory.close.assert_awaited_once()
    assert p.PAUSED in latest(session).text
    assert ctx.db.mgram_get(bid) is None
