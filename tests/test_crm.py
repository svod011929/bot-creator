"""Local SQLite CRM, permissions, history, filters, concurrency and migration."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier, Event

import pytest

from creator import crm
from creator import platform_config as policy
from creator.config import Config
from creator.db import DB
from creator.staff_access import ALL, save_grant

ROOT = 10
ROOT2 = 11
APPROVER = 12
CLIENT = 30
OTHER = 31
STAFF = 32
NOW = 1_798_000_000


@pytest.fixture
def db(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as obj:
        for uid in (ROOT, ROOT2, APPROVER, CLIENT, OTHER, STAFF):
            obj.upsert_user(uid, f"fixture_{uid}", f"Клиент {uid}")
        yield obj


@pytest.fixture
def cfg():
    return Config(admin_ids={ROOT, ROOT2}, withdraw_approver_id=APPROVER)


def change(db, cfg, uid=CLIENT, action="stage", value="followup", actor=ROOT, rev=None):
    return crm.change(db, cfg, actor, uid, action, value, crm.profile(db, uid).revision if rev is None else rev)


def seed_bot(db, uid=CLIENT, template="clicker", title="Пример", **fields):
    draft = db.create_draft(uid, template, "fixture-secret-token", "fixture_bot", title)
    bid = db.materialize_draft(draft, 1000)
    db.update_bot(bid, **fields)
    return bid


def ids(page):
    return [row["id"] for row in page.rows]


def test_default_profile_and_no_implicit_writes(db):
    assert crm.profile(db, CLIENT) == crm.Profile(CLIENT)
    assert crm.orders_allowed(db, CLIENT)
    assert db.scalar("SELECT COUNT(*) FROM crm_clients") == 0
    assert db.admin_actions_count() == 0


@pytest.mark.parametrize("value", list(crm.STAGES))
def test_stages_do_not_change_ban_balance_or_bots(db, cfg, value):
    bid = seed_bot(db)
    db.change_balance(CLIENT, 1000, "topup", "fixture")
    before = dict(db.bot(bid))
    item = change(db, cfg, value=value)
    assert item.stage == value and item.orders_paused == 0
    assert crm.orders_allowed(db, CLIENT)
    assert db.user(CLIENT)["banned"] == 0 and db.user(CLIENT)["balance"] == 1000
    assert dict(db.bot(bid)) == before
    assert db.admin_actions_count() == (value != "normal")


@pytest.mark.parametrize("value", list(crm.NOTES))
def test_structured_note_is_versioned_and_repeatable(db, cfg, value):
    first = change(db, cfg, action="note", value=value)
    second = change(db, cfg, action="note", value=value)
    assert first.revision == 1 and second.revision == 2
    assert second.stage == "normal" and second.orders_paused == 0
    rows = crm.history(db, CLIENT).rows
    assert [(r["action"], r["new_value"]) for r in rows] == [("note", value), ("note", value)]
    assert db.admin_actions_count() == 2


def test_personal_pause_is_independent_of_global_policy(db, cfg):
    bid = seed_bot(db)
    before = dict(db.bot(bid))
    change(db, cfg, action="orders", value="1")
    assert not crm.orders_allowed(db, CLIENT) and crm.orders_allowed(db, OTHER)
    assert policy.allowed(db, "orders", "clicker")
    policy.change(db, cfg, ROOT, "orders.all", 0, 0)
    change(db, cfg, action="orders", value="0")
    assert crm.orders_allowed(db, CLIENT) and not policy.allowed(db, "orders", "clicker")
    assert dict(db.bot(bid)) == before and not db.user(CLIENT)["banned"]


@pytest.mark.parametrize("uid", [ROOT, ROOT2, APPROVER])
def test_protected_accounts_cannot_be_paused(db, cfg, uid):
    with pytest.raises(crm.CRMError):
        change(db, cfg, uid=uid, action="orders", value="1")
    assert crm.orders_allowed(db, uid)


def test_pause_can_be_removed_after_promotion(db, cfg):
    change(db, cfg, action="orders", value="1")
    cfg.admin_ids.add(CLIENT)
    change(db, cfg, action="orders", value="0")
    assert crm.orders_allowed(db, CLIENT)


@pytest.mark.parametrize("actor", [STAFF, APPROVER, CLIENT, True, "10", 0])
def test_non_root_cannot_change_or_preview(db, cfg, actor):
    save_grant(db, cfg, ROOT, STAFF, ALL, 0, None)
    before = db.admin_actions_count()
    with pytest.raises(crm.CRMError):
        change(db, cfg, actor=actor)
    with pytest.raises(crm.CRMError):
        crm.preview(db, cfg, actor, CLIENT, "stage", "priority")
    assert crm.profile(db, CLIENT).revision == 0 and db.admin_actions_count() == before


@pytest.mark.parametrize("action,value", [("balance", "500"), ("stage", "unknown"), ("orders", "2"),
    ("orders", True), ("note", "free-form secret"), ("note", "contact; DROP TABLE users"), ([], "contact")])
def test_invalid_mutations_rejected(db, cfg, action, value):
    with pytest.raises(crm.CRMError):
        change(db, cfg, action=action, value=value)
    assert db.scalar("SELECT COUNT(*) FROM crm_clients") == 0 and db.admin_actions_count() == 0


@pytest.mark.parametrize("uid", [0, -1, True, "30", 2**52, 999])
def test_invalid_or_missing_client(db, cfg, uid):
    with pytest.raises(crm.CRMError):
        crm.change(db, cfg, ROOT, uid, "stage", "priority", 0)
    with pytest.raises(crm.CRMError):
        crm.preview(db, cfg, ROOT, uid, "stage", "priority")
    assert db.admin_actions_count() == 0


@pytest.mark.parametrize("rev", [True, -1, 0.1, "0", None])
def test_invalid_revision(db, cfg, rev):
    with pytest.raises(crm.CRMError):
        crm.change(db, cfg, ROOT, CLIENT, "stage", "priority", rev)


def test_noop_does_not_increment_revision(db, cfg):
    assert change(db, cfg, value="normal").revision == 0
    assert change(db, cfg).revision == 1
    assert change(db, cfg).revision == 1
    assert db.admin_actions_count() == 1
    with pytest.raises(crm.CRMError):
        crm.preview(db, cfg, ROOT, CLIENT, "stage", "followup")


def test_preview_and_confirm_once(db, cfg):
    draft = crm.preview(db, cfg, ROOT, CLIENT, "orders", "1", ts=NOW)
    assert draft.old == "0" and draft.value == "1" and crm.orders_allowed(db, CLIENT)
    assert crm.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW + 1).revision == 1
    with pytest.raises(crm.CRMError):
        crm.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW + 2)
    assert not crm.orders_allowed(db, CLIENT) and db.admin_actions_count() == 1


@pytest.mark.parametrize("case", ["actor", "nonce", "expired", "revoked", "invalid"])
def test_invalid_confirmation(db, cfg, case):
    draft = crm.preview(db, cfg, ROOT, CLIENT, "note", "contact", ts=NOW)
    actor, nonce, stamp = ROOT, draft.nonce, NOW
    if case == "actor":
        actor = ROOT2
    elif case == "nonce":
        nonce = "invalid"
    elif case == "expired":
        stamp += crm.TTL
    elif case == "revoked":
        cfg.admin_ids.remove(ROOT)
    else:
        draft = replace(draft, action="balance")
    with pytest.raises(crm.CRMError):
        crm.confirm(db, cfg, actor, nonce, draft, ts=stamp)
    assert crm.profile(db, CLIENT).revision == 0 and db.admin_actions_count() == 0


def test_stale_preview_after_aba(db, cfg):
    draft = crm.preview(db, cfg, ROOT, CLIENT, "stage", "priority", ts=NOW)
    change(db, cfg, actor=ROOT2, value="followup")
    change(db, cfg, actor=ROOT2, value="normal")
    with pytest.raises(crm.CRMError):
        crm.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW)
    assert crm.profile(db, CLIENT).stage == "normal" and crm.profile(db, CLIENT).revision == 2


@pytest.mark.parametrize("table", ["crm_history", "admin_actions"])
def test_failed_audit_is_atomic(db, cfg, table):
    db.conn.execute(f"CREATE TRIGGER fail_crm BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'fixture'); END")
    with pytest.raises(sqlite3.IntegrityError):
        change(db, cfg, action="orders", value="1")
    assert crm.orders_allowed(db, CLIENT)
    assert crm.profile(db, CLIENT).revision == 0 and not crm.history(db, CLIENT).rows
    assert db.admin_actions_count() == 0


def test_concurrent_confirmation_one_wins(db, cfg):
    barrier = Barrier(2)
    with closing(DB(db.path)) as second, ThreadPoolExecutor(max_workers=2) as pool:
        def attempt(connection, actor, value):
            draft = crm.preview(connection, cfg, actor, CLIENT, "stage", value, ts=NOW)
            barrier.wait(timeout=5)
            try:
                return crm.confirm(connection, cfg, actor, draft.nonce, draft, ts=NOW).revision
            except crm.CRMError:
                return 0

        one = pool.submit(attempt, db, ROOT, "followup")
        two = pool.submit(attempt, second, ROOT2, "priority")
        assert sorted([one.result(timeout=10), two.result(timeout=10)]) == [0, 1]
    assert crm.profile(db, CLIENT).revision == 1 and db.admin_actions_count() == 1


def test_order_admission_can_share_write_transaction(db, cfg):
    # The real service wraps new balance purchases and invoice records in DB.tx.
    with closing(DB(db.path)) as second, ThreadPoolExecutor(max_workers=1) as pool:
        ready = Event()

        def attempt():
            ready.set()
            with second.tx():
                return crm.orders_allowed(second, CLIENT)

        with db.tx():
            change(db, cfg, action="orders", value="1")
            future = pool.submit(attempt)
            assert ready.wait(5)
        assert future.result(timeout=10) is False


def test_history_paginates_without_old_limit(db, cfg):
    for _ in range(67):
        change(db, cfg, action="note", value="contact")
    first, last = crm.history(db, CLIENT), crm.history(db, CLIENT, 999)
    assert (first.total, first.pages, first.page) == (67, 9, 0)
    assert [r["revision"] for r in first.rows] == list(range(67, 59, -1))
    assert [r["revision"] for r in last.rows] == [3, 2, 1]
    assert not crm.history(db, OTHER).rows


def test_clients_search_and_combined_filters(db, cfg):
    db.upsert_user(CLIENT, "one_fixture", "Анна-Петрова")
    db.upsert_user(OTHER, "two_fixture", "Анна Сидорова")
    change(db, cfg, value="priority")
    change(db, cfg, action="orders", value="1")
    seed_bot(db)
    assert ids(crm.clients(db, "priority", "paused", "АННА")) == [CLIENT]
    assert ids(crm.clients(db, "priority", "withbots", "@ONE_FIXTURE")) == [CLIENT]
    assert set(ids(crm.clients(db, query="анна"))) == {CLIENT, OTHER}
    assert ids(crm.clients(db, query="АННА-ПЕТРОВА")) == [CLIENT]
    assert ids(crm.clients(db, query=str(OTHER))) == [OTHER]
    assert not crm.clients(db, "resolved", "paused", "анна").rows
    db.set_banned(OTHER, True)
    assert ids(crm.clients(db, "normal", "banned")) == [OTHER]
    assert set(crm.clients(db).rows[0].keys()) == {"id", "username", "full_name", "banned", "stage", "orders_paused", "bots"}


def test_bot_catalog_filters_owner_status_and_projection(db):
    match = seed_bot(db, title="Мой Бот", status="running", vip=1)
    seed_bot(db, title="Мой Бот", status="error", vip=1)
    seed_bot(db, template="starbot", title="Мой Бот", status="running", vip=1)
    seed_bot(db, uid=OTHER, title="Мой Бот", status="running", vip=1)
    seed_bot(db, title="Мой Бот", status="running", vip=1, deleted=1)
    seed_bot(db, title="Мой Бот", status="running", vip=0)
    result = crm.bots(db, "running", "clicker", "vip", CLIENT, "МОЙ БОТ")
    assert ids(result) == [match]
    assert "token" not in result.rows[0].keys() and "last_error" not in result.rows[0].keys()
    assert "fixture-secret-token" not in repr(dict(result.rows[0]))
    assert ids(crm.bots(db, query=str(match))) == [match]


def test_sale_and_hosting_filters_and_summary(db):
    a = seed_bot(db, status="running", vip=1, hosting_balance=1000, sale_price=500)
    b = seed_bot(db, status="error", hosting_balance=0)
    seed_bot(db, status="running", deleted=1, hosting_balance=8000)
    seed_bot(db, uid=OTHER, hosting_balance=2000)
    assert ids(crm.bots(db, flag="sale")) == [a]
    assert ids(crm.bots(db, flag="empty")) == [b]
    assert dict(crm.client_summary(db, CLIENT)) == {"total": 2, "running": 1, "errors": 1, "vip": 1, "hosting": 1000}
    assert dict(crm.client_summary(db, ROOT)) == {"total": 0, "running": 0, "errors": 0, "vip": 0, "hosting": 0}


def test_catalog_pagination_not_limited(db):
    for uid in range(1000, 1530):
        db.upsert_user(uid, None, f"Пользователь {uid}")
    result = crm.clients(db, query="пользователь", page=99999)
    assert (result.total, result.pages, result.page) == (530, 67, 66)
    assert ids(result) == [1001, 1000]


@pytest.mark.parametrize("raw", ["", " ", "x" * 65, "%", "_ %", "https://example.com", "123456:secret",
    "' OR 1=1", "0", "9" * 20, str(2**63), "-1", None, "a\x00b"])
def test_query_rejects_bad_input(raw):
    with pytest.raises(crm.CRMError):
        crm.normalize_query(raw)


@pytest.mark.parametrize("raw,expected", [(" @Demo_Bot ", "demo_bot"), ("АННА-ПЕТРОВА", "анна-петрова"),
    ("Мой   Бот", "мой бот"), ("00030", "30"), ("ЁЛКА", "ёлка")])
def test_query_normalization(raw, expected):
    assert crm.normalize_query(raw) == expected


@pytest.mark.parametrize("kwargs", [{"status": "x"}, {"template": "x"}, {"flag": "x"}, {"owner": -1},
    {"owner": True}, {"page": -1}, {"page": True}])
def test_invalid_bot_catalog_filters(db, kwargs):
    with pytest.raises(crm.CRMError):
        crm.bots(db, **kwargs)


def test_migration_additive_and_reopen_preserves_profiles(db, cfg):
    bid = seed_bot(db)
    db.change_balance(CLIENT, 1000, "topup", "fixture")
    db.conn.execute("DROP TABLE crm_history")
    db.conn.execute("DROP TABLE crm_clients")
    with closing(DB(db.path)) as reopened:
        assert crm.orders_allowed(reopened, CLIENT)
        change(reopened, cfg, action="orders", value="1")
    with closing(DB(db.path)) as reopened:
        assert not crm.orders_allowed(reopened, CLIENT)
        assert crm.profile(reopened, CLIENT).revision == 1 and reopened.admin_actions_count() == 1
        assert reopened.user(CLIENT)["balance"] == 1000 and reopened.bot(bid)["hosting_balance"] == 1000
        assert reopened.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
