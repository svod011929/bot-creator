"""Actual dispatcher paths for the corrected full-admin navigation."""
from __future__ import annotations

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update

from creator import admin_navigation as nav
from creator.platform_config import allowed
from creator.staff_access import ALL, save_grant
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401


def latest(session):
    return next(m for m in reversed(session.requests) if isinstance(m, (SendMessage, EditMessageText)))


def rows(session):
    return [[button.callback_data for button in row] for row in latest(session).reply_markup.inline_keyboard]


def paths(session):
    return {data for row in rows(session) for data in row}


async def test_actual_admin_root_has_new_version_and_exact_layout(env):  # noqa: F811
    _, feed, session = env
    await feed(msg_update(ADMIN, "/admin"))
    assert "меню 7Б.2" in latest(session).text
    assert rows(session) == [[link.data for link in row] for row in nav.ROOT]
    assert "/reply" not in latest(session).text
    await feed(cb_update(ADMIN, "a:main"))
    assert rows(session) == [[link.data for link in row] for row in nav.ROOT]


@pytest.mark.parametrize("key", ["clients", "bots", "fin", "bc", "system", "settings",
                                "integ", "maintenance", "providers", "reports", "more"])
async def test_sections_render_and_return_to_panel(env, key):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, f"a:g:{key}"))
    expected = nav.sections(approver=ctx.cfg.approver == ADMIN, tgrass=ctx.tgrass is not None,
                            piarflow=ctx.piarflow is not None, webhooks=bool(getattr(ctx, "unsub", None)))[key]
    assert expected.title in latest(session).text
    expected_rows = [[link.data for link in row] for row in expected.rows + (nav.footer(key),)]
    if key == "settings":
        expected_rows.insert(-1, ["a:github:0"])
        expected_rows.insert(-1, ["ds:home"])
    assert rows(session) == expected_rows
    await feed(cb_update(ADMIN, "a:main"))
    assert "меню 7Б.2" in latest(session).text


@pytest.mark.parametrize("key", ["clients", "bots"])
async def test_direct_crm_catalog_returns_to_its_section(env, key):  # noqa: F811
    _, feed, session = env
    await feed(cb_update(ADMIN, f"a:g:{key}"))
    assert f"crm:open:{key}" in paths(session)
    await feed(cb_update(ADMIN, f"crm:open:{key}"))
    assert "CRM" in latest(session).text
    assert f"a:g:{key}" in paths(session) and "a:main" in paths(session)
    await feed(cb_update(ADMIN, f"a:g:{key}"))
    assert "Панель /" in latest(session).text


async def test_team_visible_in_more_and_legacy_links_still_resolve(env):  # noqa: F811
    _, feed, session = env
    await feed(msg_update(ADMIN, "/admin"))
    assert "a:g:more" in paths(session)
    await feed(cb_update(ADMIN,"a:g:more"))
    assert "a:staff:0" in paths(session)
    await feed(cb_update(ADMIN, "a:staff:0"))
    assert "Команда и права" in latest(session).text and "a:main" in paths(session)
    for key, action in (("people", "crm:home"), ("tools", "a:diag")):
        await feed(cb_update(ADMIN, f"a:g:{key}"))
        assert action in paths(session)
        assert "a:main" in paths(session)


async def test_only_approver_sees_withdrawal_link_in_finance(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.withdraw_approver_id = ADMIN
    ctx.cfg.admin_ids.add(OWNER)
    await feed(cb_update(ADMIN, "a:g:fin"))
    assert "a:wd:0" in paths(session)
    await feed(cb_update(OWNER, "a:g:fin"))
    assert "a:wd:0" not in paths(session)


async def test_switching_sections_discards_config_confirmation(env):  # noqa: F811
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "cf:edit:orders.clicker:off"))
    confirmation = next(path for path in paths(session) if path.startswith("cf:confirm:"))
    await feed(cb_update(ADMIN, "a:g:clients"))
    await feed(cb_update(ADMIN, confirmation))
    assert allowed(ctx.db, "orders", "clicker")
    assert "устарел" in session.of(AnswerCallbackQuery)[-1].text.lower()


@pytest.mark.parametrize("path", ["a:g:clients", "a:g:bots", "a:g:system", "a:g:providers", "a:g:maintenance"])
async def test_private_full_admin_check_for_new_routes(env, path):  # noqa: F811
    ctx, feed, session = env
    staff = 92222
    ctx.db.upsert_user(staff, None, "Staff")
    save_grant(ctx.db, ctx.cfg, ADMIN, staff, ALL, 0, None)
    session.clear()
    for uid in (OWNER, staff):
        await feed(cb_update(uid, path))
    update = cb_update(ADMIN, path).model_dump(by_alias=True, exclude_none=True)
    update["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group", "title": "g"}
    await feed(Update.model_validate(update))
    assert not any("Панель /" in text for text in session.texts())


async def test_unknown_group_still_returns_controlled_error(env):  # noqa: F811
    _, feed, session = env
    await feed(cb_update(ADMIN, "a:g:not-real"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Кнопка устарела"


async def test_instance_link_visibility(env):  # noqa: F811
    from types import SimpleNamespace

    from creator.owner_catalog import github_visible, home

    ctx, feed, session = env
    assert github_visible(ctx.db)
    await feed(cb_update(OWNER, "a:github:0"))
    assert github_visible(ctx.db)
    await feed(cb_update(ADMIN, "a:github:0"))
    assert "a:github:1" in paths(session)
    assert not github_visible(ctx.db)
    for count in (0, 1):
        for uid in (OWNER, ADMIN):
            assert "home:github" not in str(home(ctx, uid, SimpleNamespace(total=count)))
    await feed(cb_update(OWNER, "home:github"))
    assert "github.com" not in str(latest(session).reply_markup)
    assert "home:create" in paths(session) and "home:github" not in paths(session)
    await feed(cb_update(ADMIN, "a:github:1"))
    await feed(cb_update(OWNER, "home:main"))
    assert "home:github" in paths(session)
