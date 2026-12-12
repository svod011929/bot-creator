"""Мультивыбор в «Проблемных ботах»: выбор, страницы, чистка, массовые действия, изоляция админов (u264)."""
from aiogram.methods import AnswerCallbackQuery, EditMessageText

from creator.handlers.admin import _selection_hash
from tests.conftest import cb_update
from tests.test_admin_panel import _alive, inline, seed_bots
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401

ADMIN2 = 778


def last(session):
    return session.of(EditMessageText)[-1]


def datas(session):
    return [d for _, d in inline(last(session))]


def sel(ctx, uid=ADMIN):
    return ctx.admin_bot_selections.get(uid, set())


async def test_select_toggle_marks_counts_and_clears(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="error")
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[0]}:0"))
    assert sel(ctx) == {ids[0]}
    m = last(session)
    assert "выбрано: 1" in m.text and ("Снять", f"a:problems:select:{ids[0]}:0") in inline(m)
    assert "a:problems:mass:restart" in datas(session) and "a:problems:clear:0" in datas(session)
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[1]}:0"))
    assert sel(ctx) == {ids[0], ids[1]}
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[0]}:0"))
    assert sel(ctx) == {ids[1]}
    await feed(cb_update(ADMIN, "a:problems:clear:0"))
    assert ADMIN not in ctx.admin_bot_selections
    assert "выбрано: 0" in last(session).text
    assert not [d for d in datas(session) if d.startswith("a:problems:mass:")]


async def test_select_ignores_non_error_and_unknown_bots(env):  # noqa: F811
    ctx, feed, session = env
    seed_bots(ctx, 1, status="error")
    running = seed_bots(ctx, 1, status="running")[-1]
    for bot_id in (running, 99999):
        await feed(cb_update(ADMIN, f"a:problems:select:{bot_id}:0"))
    assert not sel(ctx)


async def test_selection_persists_across_pages_and_reopen_and_keeps_page(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 12, status="error")  # PAGE=10: страница 1 содержит два самых старых
    oldest = ids[0]
    await feed(cb_update(ADMIN, "a:problems:1"))
    assert f"a:problems:select:{oldest}:1" in datas(session)
    await feed(cb_update(ADMIN, f"a:problems:select:{oldest}:1"))
    m = last(session)
    assert "a:problems:0" in datas(session) and "a:problems:2" not in datas(session)  # остались на странице 2
    assert ("Снять", f"a:problems:select:{oldest}:1") in inline(m)
    assert "a:problems:clear:1" in datas(session)
    for target in ("a:problems:0", "a:problems", "a:problems:1"):
        await feed(cb_update(ADMIN, target))
        assert "выбрано: 1" in last(session).text
        assert "a:problems:mass:delete" in datas(session)
    await feed(cb_update(ADMIN, "a:problems:clear:1"))
    assert "выбрано: 0" in last(session).text and "a:problems:select:%d:1" % oldest in datas(session)


async def test_stale_bots_are_pruned_before_render(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 3, status="error")
    for i in ids[:2]:
        await feed(cb_update(ADMIN, f"a:problems:select:{i}:0"))
    ctx.db.update_bot(ids[0], status="running")
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET deleted=1 WHERE id=?", (ids[1],))
    await feed(cb_update(ADMIN, "a:problems"))
    assert "выбрано: 0" in last(session).text
    assert not sel(ctx)
    assert not [d for d in datas(session) if d.startswith("a:problems:mass:")]
    # то же через a:mass:* (возврат на экран)
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[2]}:0"))
    ctx.db.update_bot(ids[2], status="stopped")
    await feed(cb_update(ADMIN, "a:mass:del_error_ask"))
    assert "error нет" in last(session).text
    assert not sel(ctx)


async def test_restart_and_stop_affect_only_selected_error_bots(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 4, status="error")
    running = seed_bots(ctx, 1, status="running")[-1]
    calls = []

    async def fake_restart(bot_id, **kw):
        calls.append(("restart", bot_id))

    async def fake_stop(bot_id, status="stopped"):
        calls.append(("stop", bot_id))

    monkeypatch.setattr(ctx.sup, "restart", fake_restart)
    monkeypatch.setattr(ctx.sup, "stop", fake_stop)
    for i in (ids[0], ids[2]):
        await feed(cb_update(ADMIN, f"a:problems:select:{i}:0"))
    session.requests.clear()
    await feed(cb_update(ADMIN, "a:problems:mass:restart"))
    assert calls == [("restart", ids[0]), ("restart", ids[2])]
    assert len(session.of(AnswerCallbackQuery)) == 1
    assert "Перезапущено: 2" in last(session).text and "выбрано: 0" in last(session).text
    assert not sel(ctx)
    assert any(r["action"] == "selected_restart_error" for r in ctx.db.all("SELECT action FROM admin_actions"))
    calls.clear()
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[1]}:0"))
    await feed(cb_update(ADMIN, "a:problems:mass:stop"))
    assert calls == [("stop", ids[1])] and ids[3] not in [c[1] for c in calls] and running not in [c[1] for c in calls]
    assert "Остановлено: 1" in last(session).text


async def test_restart_stop_delete_with_no_actual_selection_say_nothing_left(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 2, status="error")
    calls = []

    async def fake(bot_id, **kw):
        calls.append(bot_id)

    monkeypatch.setattr(ctx.sup, "restart", fake)
    monkeypatch.setattr(ctx.sup, "stop", fake)
    for action in ("restart", "stop", "delete"):
        await feed(cb_update(ADMIN, f"a:problems:mass:{action}"))
        assert "Выбранных ботов больше нет" in last(session).text
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[0]}:0"))
    ctx.db.update_bot(ids[0], status="running")  # устарел
    for action in ("restart", "stop"):
        await feed(cb_update(ADMIN, f"a:problems:mass:{action}"))
        assert "Выбранных ботов больше нет" in last(session).text and "Перезапущено: 0" not in last(session).text
    assert calls == [] and _alive(ctx) == set(ids)


async def test_delete_selected_needs_hash_confirmation(env, monkeypatch):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 4, status="error")
    running = seed_bots(ctx, 1, status="running")[-1]
    with ctx.db.tx() as c:
        c.execute("UPDATE bots SET hosting_balance=5000 WHERE id=?", (ids[0],))
    for i in (ids[0], ids[1]):
        await feed(cb_update(ADMIN, f"a:problems:select:{i}:0"))
    await feed(cb_update(ADMIN, "a:problems:mass:delete"))
    m = last(session)
    h = _selection_hash([ids[0], ids[1]])
    assert f"ID: {ids[0]}, {ids[1]}" in m.text and "остаток хостинга" in m.text and "необратимо" in m.text
    assert ("✅ Да, удалить 2", f"a:problems:mass:delete_confirm:{h}") in inline(m)
    assert _alive(ctx) == set(ids) | {running}  # само по себе показ ничего не удаляет
    # без хэша, со старым числом, с чужим хэшем: ничего не удаляется
    for data in ("a:problems:mass:delete_confirm", "a:problems:mass:delete_confirm:2",
                 f"a:problems:mass:delete_confirm:{_selection_hash([ids[0], ids[2]])}"):
        session.requests.clear()
        await feed(cb_update(ADMIN, data))
        assert _alive(ctx) == set(ids) | {running}
        assert len(session.of(AnswerCallbackQuery)) == 1
        assert sel(ctx) == {ids[0], ids[1]}
    # состав выбора изменился после показа подтверждения: старый хэш не работает
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[2]}:0"))
    await feed(cb_update(ADMIN, f"a:problems:mass:delete_confirm:{h}"))
    assert _alive(ctx) == set(ids) | {running}
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[2]}:0"))
    # верный хэш: удаляются только выбранные, сбой одного репортится
    real_delete = ctx.delete_bot

    async def flaky(bot_id):
        if bot_id == ids[1]:
            raise RuntimeError("boom")
        await real_delete(bot_id)

    monkeypatch.setattr(ctx, "delete_bot", flaky)
    await feed(cb_update(ADMIN, f"a:problems:mass:delete_confirm:{h}"))
    assert "Удалено: 1" in last(session).text and f"не удалось: {ids[1]}" in last(session).text
    assert _alive(ctx) == {ids[1], ids[2], ids[3], running}
    assert not sel(ctx)
    assert ctx.db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='selected_delete_error'") == 1


async def test_selections_are_isolated_between_admins(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.admin_ids.add(ADMIN2)
    ids = seed_bots(ctx, 3, status="error")
    await feed(cb_update(ADMIN, f"a:problems:select:{ids[0]}:0"))
    await feed(cb_update(ADMIN2, f"a:problems:select:{ids[1]}:0"))
    assert sel(ctx, ADMIN) == {ids[0]} and sel(ctx, ADMIN2) == {ids[1]}
    await feed(cb_update(ADMIN2, "a:problems"))
    assert "выбрано: 1" in last(session).text
    await feed(cb_update(ADMIN2, "a:problems:clear:0"))
    assert sel(ctx, ADMIN) == {ids[0]} and ADMIN2 not in ctx.admin_bot_selections
    # хэш подтверждения другого админа не подходит
    await feed(cb_update(ADMIN, "a:problems:mass:delete"))
    h = _selection_hash([ids[0]])
    await feed(cb_update(ADMIN2, f"a:problems:select:{ids[2]}:0"))
    await feed(cb_update(ADMIN2, f"a:problems:mass:delete_confirm:{h}"))
    assert _alive(ctx) == set(ids)


async def test_non_admin_is_denied_everywhere_and_unknown_mass_action(env):  # noqa: F811
    ctx, feed, session = env
    ids = seed_bots(ctx, 2, status="error")
    n = len(session.of(EditMessageText))
    for data in (f"a:problems:select:{ids[0]}:0", "a:problems:clear:0", "a:problems:mass:restart",
                 "a:problems:mass:stop", "a:problems:mass:delete",
                 f"a:problems:mass:delete_confirm:{_selection_hash(ids)}"):
        await feed(cb_update(OWNER, data))
    assert len(session.of(EditMessageText)) == n
    assert not ctx.admin_bot_selections and _alive(ctx) == set(ids)
    session.requests.clear()
    await feed(cb_update(ADMIN, "a:problems:mass:explode"))
    assert len(session.of(AnswerCallbackQuery)) == 1 and not session.of(EditMessageText)
    assert _alive(ctx) == set(ids)
