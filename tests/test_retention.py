"""Reminder state and delivery on real SQLite; no Telegram dependencies."""
from __future__ import annotations

import asyncio
import concurrent.futures
import sqlite3
from datetime import datetime

import pytest

from child.db import ChildDB
from child.files import write_config
from child.retention import BATCH, DAY, TZ, Retention, RetentionError, daytime, identity, next_epoch, segments

OWNER, A, B, C = 1, 10, 20, 30


def stamp(value="2026-11-01T11:00:00"):
    return int(datetime.fromisoformat(value).replace(tzinfo=TZ).timestamp())


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "bot.db"
    db = ChildDB(path)
    for uid in (OWNER, A, B, C):
        db.upsert_user(uid, None, "Fixture", None)
    cfg = {"owner_id": OWNER, "token": "42:FIXTURE"}
    write_config(tmp_path, cfg)
    clock = [stamp()]
    r = Retention(db, lambda: identity(tmp_path), clock=lambda: clock[0])
    yield r, db, clock, tmp_path, cfg
    db.conn.close()


def enable(r, days=7):
    owner, p = r.current()
    return r.set_policy(owner, p.revision, enabled=True, days=days)


def consent(r, *uids):
    for uid in uids:
        r.opt_in(uid, r.current()[1].scope)


def test_default_is_off_and_never_backfills(env):
    r, db, clock, _, _ = env
    assert not r.current()[1].enabled
    assert db.scalar("SELECT COUNT(*) FROM retention_optins") == 0
    for uid in (A, B, C):
        r.visit(uid)
    clock[0] += 60 * DAY
    assert r.claim() is None
    assert db.scalar("SELECT COUNT(*) FROM retention_optins") == 0


@pytest.mark.parametrize("days", [7, 14, 30])
def test_only_consented_and_threshold(env, days):
    r, _, clock, _, _ = env
    consent(r, A)
    enable(r, days)
    clock[0] += days * DAY - 1
    assert r.claim() is None
    clock[0] += 1
    assert r.claim().uid == A
    assert r.claim() is None


@pytest.mark.parametrize("uid", [OWNER, 999, 0, -1, True])
def test_ineligible_opt_in(env, uid):
    r, _, _, _, _ = env
    with pytest.raises(RetentionError):
        consent(r, uid)


@pytest.mark.parametrize("flag", ["banned", "blocked"])
def test_ban_or_block_prevents_optin_and_delivery(env, flag):
    r, db, clock, _, _ = env
    db.exec(f"UPDATE users SET {flag}=1 WHERE id=?", B)
    with pytest.raises(RetentionError):
        consent(r, B)
    consent(r, A)
    enable(r)
    db.exec(f"UPDATE users SET {flag}=1 WHERE id=?", A)
    clock[0] += 7 * DAY
    assert r.claim() is None
    r.opt_out(A)
    assert db.scalar("SELECT COUNT(*) FROM retention_optins") == 0


def test_optout_independent_of_owner_config_and_pause(env):
    r, db, _, path, _ = env
    consent(r, A)
    (path / "config.json").write_text("{}")
    r.visit(A)
    assert r.paused
    r.opt_out(A)
    r.opt_out(A)
    assert db.scalar("SELECT COUNT(*) FROM retention_optins") == 0


@pytest.mark.parametrize("hour,expected", [(0, False), (9, False), (10, True), (19, True), (20, False), (23, False)])
def test_delivery_window(hour, expected):
    assert daytime(stamp(f"2026-11-01T{hour:02d}:00:00")) is expected


def test_repeat_optin_does_not_reset_episode(env):
    r, db, clock, _, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    a = r.claim()
    r.finish(a, True)
    before = tuple(db.one("SELECT * FROM retention_optins WHERE user_id=?", A))
    consent(r, A)
    assert tuple(db.one("SELECT * FROM retention_optins WHERE user_id=?", A)) == before
    clock[0] += 30 * DAY
    assert r.claim() is None


def test_new_visit_starts_new_episode(env):
    r, _, clock, _, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    a = r.claim()
    r.finish(a, True)
    clock[0] += DAY
    r.visit(A)
    _, counts, due = r.summary(OWNER)
    assert counts["returned"] == 1 and counts["attempted"] == due == 0
    clock[0] += 7 * DAY
    assert r.claim().uid == A


def test_visit_delays_reminder_even_when_gate_denied(env):
    r, _, clock, _, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    r.visit(A)
    assert r.claim() is None
    clock[0] += 7 * DAY
    assert r.claim().uid == A


def test_policy_pause_resume_and_change_restarts_wait(env):
    r, _, clock, _, _ = env
    p = enable(r)
    consent(r, A)
    clock[0] += 6 * DAY
    p = r.set_policy(OWNER, p.revision, enabled=False, days=7)
    clock[0] += 8 * DAY
    assert r.claim() is None
    p = r.set_policy(OWNER, p.revision, enabled=True, days=7)
    assert r.claim() is None
    clock[0] += 7 * DAY
    p = r.set_policy(OWNER, p.revision, enabled=True, days=14)
    assert r.claim() is None
    clock[0] += 14 * DAY
    assert r.claim().uid == A


@pytest.mark.parametrize("kwargs", [{"enabled": 1, "days": 7}, {"enabled": True, "days": 0},
                                    {"enabled": True, "days": "7"}, {"enabled": True, "days": 1}])
def test_invalid_policy_values(env, kwargs):
    r, _, _, _, _ = env
    with pytest.raises(RetentionError):
        r.set_policy(OWNER, "0", **kwargs)


def test_owner_only_and_stale_confirmations(env):
    r, _, _, _, _ = env
    with pytest.raises(RetentionError):
        r.set_policy(A, "0", enabled=True, days=7)
    with pytest.raises(RetentionError):
        r.summary(A)
    p = enable(r)
    with pytest.raises(RetentionError):
        r.set_policy(OWNER, "0", enabled=False, days=7)
    assert r.set_policy(OWNER, p.revision, enabled=True, days=7) == p


def test_owner_change_requires_fresh_policy_and_consent(env):
    r, db, clock, path, cfg = env
    p = enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    new = {**cfg, "owner_id": B}
    new["retention_owner_epoch"] = next_epoch(cfg, new)
    write_config(path, new)
    assert r.claim() is None and not r.current()[1].enabled
    with pytest.raises(RetentionError):
        r.opt_in(A, p.scope)
    with pytest.raises(RetentionError):
        r.summary(OWNER)
    assert r.summary(B)[1]["opted"] == 0
    enable(r)
    clock[0] += 7 * DAY
    assert r.claim() is None
    back = {**cfg, "retention_owner_epoch": next_epoch(new, cfg)}
    write_config(path, back)
    assert not r.current()[1].enabled
    assert r.summary(OWNER)[1]["opted"] == 0
    # Old consent is not used but can still be removed by its user.
    r.opt_out(A)
    assert db.scalar("SELECT COUNT(*) FROM retention_optins") == 0


@pytest.mark.parametrize("field", ["owner_id", "token"])
def test_epoch_changes_on_identity_change(field):
    prev = {"owner_id": OWNER, "token": "old", "retention_owner_epoch": "known"}
    current = {**prev, field: B if field == "owner_id" else "new"}
    assert next_epoch(prev, current) != "known"
    assert next_epoch(prev, prev) == "known"
    assert next_epoch({"owner_id": OWNER, "token": "old"}, prev) == "legacy"


@pytest.mark.parametrize("value", [{}, {"owner_id": True}, {"owner_id": 0}, {"owner_id": 1, "retention_owner_epoch": None}])
def test_invalid_config_fails_closed(tmp_path, value):
    write_config(tmp_path, value)
    with pytest.raises(RetentionError):
        identity(tmp_path)


def test_concurrent_claim_is_at_most_once(env):
    r, _, clock, path, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY

    def claim(_):
        db = ChildDB(path / "bot.db")
        try:
            other = Retention(db, lambda: identity(path), clock=lambda: clock[0])
            return other.claim()
        finally:
            db.conn.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(claim, range(8)))
    assert [a.uid for a in results if a is not None] == [A]


def test_restart_does_not_retry_unknown_attempt(env):
    r, db, clock, path, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    assert r.claim().uid == A
    r2 = Retention(db, lambda: identity(path), clock=lambda: clock[0])
    assert r2.claim() is None
    assert r2.summary(OWNER)[1]["attempted"] == 1
    assert r2.summary(OWNER)[1]["sent"] == 0


@pytest.mark.parametrize("action", ["optout", "ban", "visit", "pause", "transfer"])
def test_revalidate_before_send(env, action):
    r, db, clock, path, cfg = env
    p = enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    a = r.claim()
    assert r.ready(a)
    if action == "optout":
        r.opt_out(A)
    elif action == "ban":
        db.set_banned(A, True)
    elif action == "visit":
        clock[0] += 1
        r.visit(A)
    elif action == "pause":
        r.set_policy(OWNER, p.revision, enabled=False, days=7)
    else:
        write_config(path, {**cfg, "owner_id": B})
    assert not r.ready(a)


@pytest.mark.asyncio
async def test_batch_never_retries_uncertain_delivery(env):
    r, db, clock, _, _ = env
    enable(r)
    consent(r, A, B)
    clock[0] += 7 * DAY
    called = []

    async def fail(uid):
        called.append(uid)
        raise OSError("private provider error")

    async def no_wait(_):
        return None

    assert await r.batch(fail, pause=no_wait) == 0
    assert called == [A]
    assert db.scalar("SELECT outcome FROM retention_optins WHERE user_id=?", A) == "unconfirmed"
    assert await r.batch(fail, pause=no_wait) == 0
    assert called == [A, B]
    assert await r.batch(fail, pause=no_wait) == 0
    assert called == [A, B]


@pytest.mark.asyncio
async def test_cancellation_keeps_unknown_claim(env):
    r, db, clock, _, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY

    async def cancel(_):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await r.batch(cancel)
    assert db.scalar("SELECT outcome FROM retention_optins WHERE user_id=?", A) == "unknown"
    assert r.claim() is None


@pytest.mark.asyncio
async def test_batch_limit_and_optout_in_between(env):
    r, db, clock, _, _ = env
    enable(r)
    for uid in range(100, 120):
        db.upsert_user(uid, None, "Fixture", None)
        consent(r, uid)
    clock[0] += 7 * DAY
    called = []

    async def send(uid):
        called.append(uid)
        r.opt_out(uid + 1)

    async def no_wait(_):
        return None

    assert await r.batch(send, pause=no_wait) == BATCH
    assert called == [100, 102, 104, 106, 108]
    assert r.summary(OWNER)[1]["sent"] == BATCH


def test_claim_rolls_back_if_write_fails(env):
    r, db, clock, _, _ = env
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    db.exec("CREATE TRIGGER broken BEFORE UPDATE OF attempt_at ON retention_optins BEGIN SELECT RAISE(ABORT,'fault'); END")
    with pytest.raises(sqlite3.Error):
        r.claim()
    assert db.scalar("SELECT attempt_at FROM retention_optins WHERE user_id=?", A) is None
    db.exec("DROP TRIGGER broken")
    assert r.claim().uid == A


def test_segment_boundaries_and_no_observation(env):
    _, db, clock, _, _ = env
    assert segments(db, OWNER, clock[0])["unknown"] == 3
    db.exec("CREATE TABLE engagement_activity(user_id INTEGER, day TEXT, first_at INTEGER)")
    for uid, days in [(A, 0), (B, 6), (C, 7), (40, 13), (50, 14), (60, 29), (70, 30), (80, None), (90, 2), (100, 2)]:
        db.upsert_user(uid, None, "Fixture", None)
        if days is not None:
            at = clock[0] - days * DAY
            db.exec("INSERT INTO engagement_activity VALUES(?,?,?)", uid, datetime.fromtimestamp(at, TZ).date().isoformat(), at)
    db.set_banned(90, True)
    db.mark_blocked(100)
    # A passive/older observation does not add another person to another group.
    db.exec("INSERT INTO engagement_activity VALUES(?,?,?)", A, "2026-10-01", clock[0] - 31 * DAY)
    assert segments(db, OWNER, clock[0]) == dict(total=8, today=1, recent=1, week=2, fortnight=2, older=1, unknown=1)


def test_financial_and_existing_user_data_untouched(env):
    r, db, clock, _, _ = env
    db.add_balance(A, 12345)
    before = [tuple(row) for row in db.all("SELECT * FROM users ORDER BY id")]
    enable(r)
    consent(r, A)
    clock[0] += 7 * DAY
    a = r.claim()
    r.finish(a, True)
    r.opt_out(A)
    assert [tuple(row) for row in db.all("SELECT * FROM users ORDER BY id")] == before


def test_read_segments_does_not_modify_database(env):
    from child.retention import read_segments

    _, db, clock, path, _ = env
    before = db.conn.total_changes
    assert read_segments(path / "bot.db", OWNER, clock[0]) == segments(db, OWNER, clock[0])
    assert db.conn.total_changes == before
    with pytest.raises(sqlite3.Error):
        read_segments(path / "missing.db", OWNER, clock[0])
    assert not (path / "missing.db").exists()


def test_supervisor_epoch_survives_refresh_and_changes_on_transfer(tmp_path):
    from child.files import read_config
    from creator.config import Config
    from creator.db import DB
    from creator.supervisor import Supervisor

    cfg = Config(data_dir=tmp_path)
    db = DB(cfg.db_path)
    db.upsert_user(OWNER, None, "Owner")
    db.upsert_user(B, None, "New owner")
    bid = db.materialize_draft(db.create_draft(OWNER, "clicker", "42:FIXTURE", "fixture_bot", "Fixture"), 100)
    sup = Supervisor(db, cfg)
    try:
        d = sup.write_files(bid)
        first = read_config(d)["retention_owner_epoch"]
        sup.write_files(bid)
        assert read_config(d)["retention_owner_epoch"] == first
        db.transfer_bot(bid, B)
        sup.write_files(bid)
        second = read_config(d)["retention_owner_epoch"]
        assert second != first
        db.transfer_bot(bid, OWNER)
        sup.write_files(bid)
        assert read_config(d)["retention_owner_epoch"] not in {first, second}
    finally:
        db.close()
