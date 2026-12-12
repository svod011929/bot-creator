"""Cleanup safety rules (u267): exclusions, fail-closed reads, inactivity, read-only helpers."""
import hashlib
import sqlite3

from creator.handlers.admin import _cleanup_candidates
from creator.tgrass import (
    child_has_pending_withdrawals,
    child_has_unfinished_payouts,
    child_has_user_balances,
    child_last_activity,
)
from tests.test_admin_panel import DAY, T0, _alive, _enable_auto, _Notes, seed_bots
from tests.test_creator_flow import env  # noqa: F401

NOW = T0 + 100 * DAY
OLD = NOW - 60 * DAY      # давно (порог по умолчанию из тестов: 30 дней)
RECENT = NOW - 2 * DAY


def _child(ctx, bot_id, *, users=1, balance=0, created_at=OLD, last_daily=0, withdrawals=(), payouts=(),
           engagement=None, withdrawals_table=True, payout_table=True):
    d = ctx.sup.bot_dir(bot_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "bot.db").unlink(missing_ok=True)
    conn = sqlite3.connect(d / "bot.db")
    conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, balance INTEGER NOT NULL DEFAULT 0, "
                 "last_daily INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)")
    for i in range(users):
        conn.execute("INSERT INTO users VALUES(?,?,?,?)", (i + 1, balance if i == 0 else 0, last_daily, created_at))
    if withdrawals_table:
        conn.execute("CREATE TABLE withdrawals(id INTEGER PRIMARY KEY, status TEXT NOT NULL)")
        conn.executemany("INSERT INTO withdrawals(status) VALUES(?)", [(s,) for s in withdrawals])
    if payout_table:
        conn.execute("CREATE TABLE payout_jobs(id INTEGER PRIMARY KEY, status TEXT NOT NULL)")
        conn.executemany("INSERT INTO payout_jobs(status) VALUES(?)", [(s,) for s in payouts])
    if engagement is not None:
        conn.execute("CREATE TABLE engagement_activity(user_id INTEGER, day TEXT, first_at INTEGER)")
        conn.execute("INSERT INTO engagement_activity VALUES(1,'d',?)", (engagement,))
    conn.commit()
    conn.close()
    return d


def _ids(res):
    return {b["id"] for b, _ in res}


def _set(ctx, bot_id, **cols):
    with ctx.db.tx() as c:
        for k, v in cols.items():
            c.execute(f"UPDATE bots SET {k}=? WHERE id=?", (v, bot_id))


def _manual(ctx):
    return _ids(_cleanup_candidates(ctx, 5))


def _auto(ctx):
    return _ids(_cleanup_candidates(ctx, 5, now_ts=NOW, respect_inactive=True))


def test_clean_bot_is_candidate_for_both_modes(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    _child(ctx, a)
    _set(ctx, a, created_at=OLD)
    assert _manual(ctx) == {a} and _auto(ctx) == {a}


def test_vip_and_sale_price_excluded(env):  # noqa: F811
    ctx, _feed, _s = env
    a, b, c = seed_bots(ctx, 3, status="error")
    for i in (a, b, c):
        _child(ctx, i)
        _set(ctx, i, created_at=OLD)
    _set(ctx, a, vip=1)
    _set(ctx, b, sale_price=5000)
    assert _manual(ctx) == {c} and _auto(ctx) == {c}


def test_pending_withdrawals_excluded_paid_not(env):  # noqa: F811
    ctx, _feed, _s = env
    a, b = seed_bots(ctx, 2, status="stopped")
    _child(ctx, a, withdrawals=["pending"])
    _child(ctx, b, withdrawals=["paid", "rejected"])
    for i in (a, b):
        _set(ctx, i, created_at=OLD)
    assert _manual(ctx) == {b} and _auto(ctx) == {b}


def test_unfinished_payout_jobs_excluded(env):  # noqa: F811
    ctx, _feed, _s = env
    ids = seed_bots(ctx, 5, status="stopped")
    for i, st in zip(ids, ("queued", "submitted", "failed", "completed", "cancelled"), strict=True):
        _child(ctx, i, payouts=[st])
        _set(ctx, i, created_at=OLD)
    assert _manual(ctx) == set(ids[3:]) and _auto(ctx) == set(ids[3:])


def test_unreadable_bot_db_is_never_candidate(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    d = ctx.sup.bot_dir(a)
    d.mkdir(parents=True, exist_ok=True)
    (d / "bot.db").write_bytes(b"this is not a sqlite database" * 100)
    _set(ctx, a, created_at=OLD)
    assert child_has_pending_withdrawals(d) is None
    assert child_has_unfinished_payouts(d) is None
    assert child_has_user_balances(d) is None
    assert _manual(ctx) == set() and _auto(ctx) == set()


def test_unreadable_pending_none_excluded_even_if_users_readable(env, monkeypatch):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    _child(ctx, a)
    _set(ctx, a, created_at=OLD)
    import creator.handlers.admin as adm
    monkeypatch.setattr(adm, "child_has_pending_withdrawals", lambda d: None)
    assert _manual(ctx) == set()
    monkeypatch.undo()
    monkeypatch.setattr("creator.handlers.admin.child_has_unfinished_payouts", lambda d: None)
    assert _manual(ctx) == set()
    monkeypatch.undo()
    monkeypatch.setattr("creator.handlers.admin.child_has_user_balances", lambda d: None)
    assert _manual(ctx) == set()


def test_user_balance_positive_excluded(env):  # noqa: F811
    ctx, _feed, _s = env
    a, b = seed_bots(ctx, 2, status="stopped")
    _child(ctx, a, users=1, balance=1)
    _child(ctx, b, users=1, balance=0)
    for i in (a, b):
        _set(ctx, i, created_at=OLD)
    assert _manual(ctx) == {b} and _auto(ctx) == {b}


def test_users_without_balance_column_fail_closed(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    d = ctx.sup.bot_dir(a)
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(d / "bot.db")
    conn.execute("CREATE TABLE users(id INTEGER)")
    conn.commit()
    conn.close()
    assert child_has_user_balances(d) is None
    assert _manual(ctx) == set()


def test_missing_bot_db_means_no_data_and_is_candidate(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    d = ctx.sup.bot_dir(a)
    assert not (d / "bot.db").exists()
    assert child_has_pending_withdrawals(d) is False
    assert child_has_unfinished_payouts(d) is False
    assert child_has_user_balances(d) is False
    assert child_last_activity(d) is None
    _set(ctx, a, created_at=OLD)
    assert _manual(ctx) == {a} and _auto(ctx) == {a}


def test_missing_optional_tables_are_not_blockers(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    _child(ctx, a, withdrawals_table=False, payout_table=False)
    _set(ctx, a, created_at=OLD)
    assert _manual(ctx) == {a}


def test_inactivity_recent_activity_excluded_old_included(env):  # noqa: F811
    ctx, _feed, _s = env
    ids = seed_bots(ctx, 5, status="stopped")
    recent_reg, recent_daily, recent_eng, old_all, old_with_recent_botrow = ids
    _child(ctx, recent_reg, created_at=RECENT)
    _child(ctx, recent_daily, created_at=OLD, last_daily=RECENT)
    _child(ctx, recent_eng, created_at=OLD, engagement=RECENT)
    _child(ctx, old_all, created_at=OLD, last_daily=OLD, engagement=OLD)
    _child(ctx, old_with_recent_botrow, created_at=OLD)
    for i in ids:
        _set(ctx, i, created_at=OLD)
    _set(ctx, old_with_recent_botrow, created_at=RECENT)  # активность бота известна и старая, created_at бота не нужен
    assert _auto(ctx) == {old_all, old_with_recent_botrow}
    assert _manual(ctx) == set(ids)  # ручная очистка неактивность не учитывает


def test_inactivity_fallback_to_bot_created_at_when_activity_unknown(env):  # noqa: F811
    ctx, _feed, _s = env
    new, old = seed_bots(ctx, 2, status="stopped")   # без bot.db: активность неизвестна
    _set(ctx, new, created_at=RECENT)
    _set(ctx, old, created_at=OLD)
    assert child_last_activity(ctx.sup.bot_dir(new)) is None
    assert _auto(ctx) == {old} and _manual(ctx) == {new, old}


def test_unknown_activity_and_empty_created_at_excluded_from_auto(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    _set(ctx, a, created_at=0)
    assert _auto(ctx) == set()
    assert _manual(ctx) == {a}


def test_last_activity_uses_max_of_all_sources_and_ignores_zero_last_daily(env):  # noqa: F811
    ctx, _feed, _s = env
    (a,) = seed_bots(ctx, 1, status="stopped")
    d = _child(ctx, a, created_at=1000, last_daily=0, engagement=3000)
    assert child_last_activity(d) == 3000
    conn = sqlite3.connect(d / "bot.db")
    conn.execute("UPDATE users SET last_daily=5000")
    conn.commit()
    conn.close()
    assert child_last_activity(d) == 5000


def test_helpers_are_read_only_and_never_create_db(env, tmp_path):  # noqa: F811
    ctx, _feed, _s = env
    empty = tmp_path / "nobot"
    empty.mkdir()
    for fn in (child_last_activity, child_has_pending_withdrawals, child_has_unfinished_payouts, child_has_user_balances):
        fn(empty)
    assert list(empty.iterdir()) == []
    (a,) = seed_bots(ctx, 1, status="stopped")
    d = _child(ctx, a, balance=5, withdrawals=["pending"], payouts=["queued"], engagement=7)
    before = hashlib.sha256((d / "bot.db").read_bytes()).hexdigest()
    names = sorted(p.name for p in d.iterdir())
    for fn in (child_last_activity, child_has_pending_withdrawals, child_has_unfinished_payouts, child_has_user_balances):
        fn(d)
    _set(ctx, a, created_at=OLD)
    _auto(ctx)
    _manual(ctx)
    assert hashlib.sha256((d / "bot.db").read_bytes()).hexdigest() == before
    assert sorted(p.name for p in d.iterdir()) == names


async def test_auto_cleanup_passes_respect_inactive_true(env, monkeypatch):  # noqa: F811
    from creator import billing
    ctx, _feed, _s = env
    seen = {}

    def fake(ctx_, max_users=None, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(billing, "_cleanup_candidates", fake)
    _enable_auto(ctx, T0)
    await billing.maybe_cleanup(ctx, _Notes(), now=T0 + DAY)
    assert seen == {"now_ts": T0 + DAY, "respect_inactive": True}


async def test_auto_cleanup_end_to_end_keeps_protected_bots(env):  # noqa: F811
    from creator.billing import maybe_cleanup
    ctx, _feed, _s = env
    ids = seed_bots(ctx, 6, status="stopped")
    safe, vip, bal, pend, recent, payout = ids
    for i in ids:
        _child(ctx, i, created_at=1_000_000, last_daily=0)
        _set(ctx, i, created_at=1_000_000)
    _set(ctx, vip, vip=1)
    _child(ctx, bal, balance=10, created_at=1_000_000)
    _child(ctx, pend, withdrawals=["pending"], created_at=1_000_000)
    _child(ctx, payout, payouts=["submitted"], created_at=1_000_000)
    _child(ctx, recent, created_at=1_000_000, last_daily=T0 + DAY - 3600)
    _enable_auto(ctx, T0)
    await maybe_cleanup(ctx, _Notes(), now=T0 + DAY)
    assert _alive(ctx) == {vip, bal, pend, recent, payout}
    assert safe not in _alive(ctx)


async def test_cleanup_texts_document_new_exclusions(env):  # noqa: F811
    from aiogram.methods import EditMessageText

    from tests.conftest import cb_update
    from tests.test_creator_flow import ADMIN
    ctx, feed, session = env
    await feed(cb_update(ADMIN, "a:set:cleanup"))
    text = session.of(EditMessageText)[-1].text
    assert "зарезервировано" not in text and "не используется" not in text
    for word in ("VIP", "продаже", "выводами", "выплатами", "балансах"):
        assert word in text
    await feed(cb_update(ADMIN, "a:set:cleanup_toggle"))
    text = session.of(EditMessageText)[-1].text
    for word in ("VIP", "продаже", "выводами", "выплатами", "балансах", "активности"):
        assert word in text
