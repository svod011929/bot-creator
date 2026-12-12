"""SQLite policy, audit, confirmation, application and migration tests (no Telegram dependency)."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from creator import platform_config as p
from creator.config import Config
from creator.db import DB
from creator.lavepay import LavePayService
from creator.staff_access import ALL, save_grant

ROOT = 10
ROOT2 = 11
STAFF = 20
CLIENT = 30
OTHER = 31
NOW = 1_798_000_000


@pytest.fixture
def db(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as obj:
        for uid in (ROOT, ROOT2, STAFF, CLIENT, OTHER):
            obj.upsert_user(uid, None, f"Fixture {uid}")
        yield obj


@pytest.fixture
def cfg():
    return Config(admin_ids={ROOT, ROOT2}, withdraw_approver_id=STAFF)


def set_value(db, cfg, key, value, rev=None, actor=ROOT):
    return p.change(db, cfg, actor, key, value, p.get(db, key).revision if rev is None else rev)


def create_bot(db, template, uid=CLIENT):
    draft = db.create_draft(uid, template, f"test-{template}-{uid}", f"{template}_fixture", "Fixture")
    return db.materialize_draft(draft, 1000)


@pytest.mark.parametrize("feature", list(p.FEATURES))
def test_default_and_global_precedence(db, cfg, feature):
    assert p.allowed(db, feature)
    assert all(p.allowed(db, feature, template) for template in p.TEMPLATES)
    local = f"{feature}.clicker"
    global_key = f"{feature}.all"
    set_value(db, cfg, local, 0)
    assert not p.allowed(db, feature, "clicker")
    assert p.allowed(db, feature, "starbot") and p.allowed(db, feature)
    set_value(db, cfg, global_key, 0)
    set_value(db, cfg, local, 1)
    assert all(not p.allowed(db, feature, template) for template in p.TEMPLATES)
    set_value(db, cfg, global_key, None)
    assert p.allowed(db, feature, "clicker") and p.allowed(db, feature, "starbot")


@pytest.mark.parametrize("key", sorted(p.KEYS))
def test_every_key_can_be_changed_reset_and_restored(db, cfg, key):
    assert p.get(db, key) == p.Setting(key)
    assert set_value(db, cfg, key, 0).revision == 1
    assert p.get(db, key).enabled is False
    assert p.previous(db, key, 1) is None
    assert set_value(db, cfg, key, None).revision == 2
    assert p.get(db, key).enabled is True
    assert p.previous(db, key, 2) == 0
    assert set_value(db, cfg, key, p.previous(db, key, 2)).revision == 3
    rows, page, pages = p.history(db, key)
    assert (page, pages) == (0, 1)
    assert [(r["old_value"], r["new_value"]) for r in rows] == [(None, 0), (0, None), (None, 0)]
    assert db.admin_actions_count() == 3


@pytest.mark.parametrize("feature,template", [("unknown", None), ("orders", "unknown"), ("ideas", "clicker"),
    ("orders", "all"), (None, None), ([], None), ("orders", [])])
def test_unknown_feature_or_template_fails_closed(db, feature, template):
    assert not p.allowed(db, feature, template)


@pytest.mark.parametrize("key", ["", "orders.unknown", "ideas.clicker", "price:VIP_PRICE", "lavepay_api_key",
    "orders.clicker; DROP TABLE users", None, []])
def test_allowlist_rejects_arbitrary_keys(db, cfg, key):
    with pytest.raises(p.PolicyError):
        p.change(db, cfg, ROOT, key, 0, 0)
    assert db.scalar("SELECT COUNT(*) FROM platform_config") == 0
    assert db.admin_actions_count() == 0


@pytest.mark.parametrize("value", [-1, 2, True, False, "0", 1.5, {}, []])
def test_only_tristate_values(db, cfg, value):
    with pytest.raises(p.PolicyError):
        p.change(db, cfg, ROOT, "orders.all", value, 0)
    assert p.get(db, "orders.all").revision == 0


@pytest.mark.parametrize("revision", [-1, True, "0", 0.1, None])
def test_invalid_revision(db, cfg, revision):
    with pytest.raises(p.PolicyError):
        p.change(db, cfg, ROOT, "orders.all", 0, revision)


def test_staff_and_approver_have_no_config_mutation_rights(db, cfg):
    cfg.withdraw_approver_id = OTHER
    save_grant(db, cfg, ROOT, STAFF, ALL, 0, None)
    before = db.admin_actions_count()
    for actor in (STAFF, OTHER, CLIENT, True, "10"):
        with pytest.raises(p.PolicyError):
            p.change(db, cfg, actor, "orders.all", 0, 0)
        with pytest.raises(p.PolicyError):
            p.preview(db, cfg, actor, "orders.all", "off")
    assert p.get(db, "orders.all").revision == 0
    assert db.admin_actions_count() == before


def test_preview_has_no_effect_and_confirm_is_single_use(db, cfg):
    key = "orders.all"
    draft = p.preview(db, cfg, ROOT, key, "off", ts=NOW)
    assert draft.old_value is None and draft.value == 0 and draft.revision == 0
    assert p.allowed(db, "orders", "clicker") and db.admin_actions_count() == 0
    assert p.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW + 1).revision == 1
    assert not p.allowed(db, "orders", "clicker")
    with pytest.raises(p.PolicyError):
        p.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW + 2)
    assert db.admin_actions_count() == 1


@pytest.mark.parametrize("case", ["actor", "nonce", "expired", "revoked", "invalid"])
def test_bad_confirmation_is_rejected(db, cfg, case):
    draft = p.preview(db, cfg, ROOT, "orders.all", "off", ts=NOW)
    actor, nonce, ts = ROOT, draft.nonce, NOW
    if case == "actor":
        actor = ROOT2
    elif case == "nonce":
        nonce = "bad"
    elif case == "expired":
        ts += p.CONFIRM_TTL
    elif case == "revoked":
        cfg.admin_ids.remove(ROOT)
    elif case == "invalid":
        draft = replace(draft, key="not-allowed")
    with pytest.raises(p.PolicyError):
        p.confirm(db, cfg, actor, nonce, draft, ts=ts)
    assert p.allowed(db, "orders", "clicker") and db.admin_actions_count() == 0


def test_aba_does_not_restore_stale_preview(db, cfg):
    key = "orders.all"
    draft = p.preview(db, cfg, ROOT, key, "off", ts=NOW)
    set_value(db, cfg, key, 0, actor=ROOT2)
    set_value(db, cfg, key, None, actor=ROOT2)
    assert p.get(db, key).value == draft.old_value
    with pytest.raises(p.PolicyError):
        p.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW)
    assert p.get(db, key).revision == 2


def test_undo_is_a_new_audited_version(db, cfg):
    key = "orders.all"
    with pytest.raises(p.PolicyError):
        p.preview(db, cfg, ROOT, key, "undo")
    set_value(db, cfg, key, 0)
    draft = p.preview(db, cfg, ROOT, key, "undo", ts=NOW)
    assert draft.value is None and draft.old_value == 0
    assert p.confirm(db, cfg, ROOT, draft.nonce, draft, ts=NOW).revision == 2
    assert p.allowed(db, "orders", "clicker")
    with pytest.raises(p.PolicyError):
        p.preview(db, cfg, ROOT, key, "default")
    with pytest.raises(p.PolicyError):
        p.previous(db, key, 1)
    assert db.admin_actions_count() == 2


@pytest.mark.parametrize("table", ["admin_actions", "platform_config_history"])
def test_failed_audit_rolls_back_policy_and_both_journals(db, cfg, table):
    key = "orders.all"
    db.conn.execute(f"CREATE TRIGGER fail_config BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'fixture'); END")
    with pytest.raises(sqlite3.IntegrityError):
        set_value(db, cfg, key, 0)
    assert p.get(db, key) == p.Setting(key)
    assert db.admin_actions_count() == 0
    assert db.scalar("SELECT COUNT(*) FROM platform_config_history") == 0


def test_parallel_admins_only_one_revision_wins(db, cfg):
    key = "tgrass.clicker"
    with closing(DB(db.path)) as second:
        barrier = Barrier(2)

        def attempt(conn, actor, value):
            barrier.wait(timeout=5)
            try:
                return p.change(conn, cfg, actor, key, value, 0).revision
            except p.PolicyError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(attempt, db, ROOT, 0)
            two = pool.submit(attempt, second, ROOT2, 1)
            assert sorted([one.result() or 0, two.result() or 0]) == [0, 1]
    assert p.get(db, key).revision == 1 and db.admin_actions_count() == 1


@pytest.mark.parametrize("feature,lookup,setter", [("tgrass", "tgrass", "tgrass_set"),
    ("piarflow", "pf", "pf_set"), ("boostly", "boostly", "boostly_set")])
def test_paused_application_does_not_change_existing_or_other_template(db, cfg, feature, lookup, setter):
    bot1 = create_bot(db, "clicker")
    bot2 = create_bot(db, "starbot")
    bot3 = create_bot(db, "clicker", OTHER)
    assert p.submit_application(db, feature, bot1, CLIENT, 100)
    getattr(db, setter)(bot1, status="approved")
    before = dict(getattr(db, lookup)(bot1))
    set_value(db, cfg, f"{feature}.clicker", 0)
    with pytest.raises(p.AdmissionClosed):
        p.submit_application(db, feature, bot1, CLIENT, 100)
    with pytest.raises(p.AdmissionClosed):
        p.submit_application(db, feature, bot3, OTHER, 100)
    assert dict(getattr(db, lookup)(bot1)) == before
    assert getattr(db, lookup)(bot3) is None
    assert p.submit_application(db, feature, bot2, CLIENT, 100)
    assert db.bot(bot1)["desired"] == 1
    set_value(db, cfg, f"{feature}.clicker", None)
    assert p.submit_application(db, feature, bot3, OTHER, 100)


@pytest.mark.parametrize("feature", ["tgrass", "piarflow", "boostly"])
def test_request_requires_fresh_owner_and_existing_bot(db, feature):
    bid = create_bot(db, "clicker")
    with pytest.raises(p.PolicyError):
        p.submit_application(db, feature, bid, OTHER, 100)
    with pytest.raises(p.PolicyError):
        p.submit_application(db, feature, 999, CLIENT, 100)
    db.update_bot(bid, owner_id=OTHER)
    with pytest.raises(p.PolicyError):
        p.submit_application(db, feature, bid, CLIENT, 100)
    assert p.submit_application(db, feature, bid, OTHER, 100)


def test_idea_pause_only_blocks_new_submissions(db, cfg):
    iid = p.submit_idea(db, CLIENT, "First fixture idea")
    set_value(db, cfg, "ideas.all", 0)
    with pytest.raises(p.AdmissionClosed):
        p.submit_idea(db, CLIENT, "Second fixture idea")
    assert db.idea_vote(iid, OTHER)
    assert db.idea_get(iid)["votes"] == 1
    set_value(db, cfg, "ideas.all", None)
    assert p.submit_idea(db, CLIENT, "Third fixture idea") > iid


def test_history_pagination_and_noop(db, cfg):
    key = "ideas.all"
    for i in range(13):
        set_value(db, cfg, key, i % 2)
    assert set_value(db, cfg, key, 0).revision == 13
    assert db.admin_actions_count() == 13
    rows, page, pages = p.history(db, key, 99)
    assert (page, pages) == (2, 3) and [r["revision"] for r in rows] == [1]
    rows, page, pages = p.history(db, key)
    assert (page, pages) == (0, 3) and [r["revision"] for r in rows] == list(range(13, 7, -1))


def test_additive_schema_migration_preserves_existing_data(db, cfg):
    bid = create_bot(db, "clicker")
    db.change_balance(CLIENT, 12345, "topup", "fixture")
    db.kv_set("price:PRICE_CLICKER", "500")
    db.conn.execute("DROP TABLE platform_config_history")
    db.conn.execute("DROP TABLE platform_config")
    with closing(DB(db.path)) as reopened:
        assert p.allowed(reopened, "orders", "clicker")
        assert reopened.user(CLIENT)["balance"] == 12345 and reopened.bot(bid)["desired"] == 1
        assert reopened.kv_get("price:PRICE_CLICKER") == "500"
        set_value(reopened, cfg, "orders.all", 0)
    with closing(DB(db.path)) as reopened:
        assert not p.allowed(reopened, "orders", "clicker")
        assert p.get(reopened, "orders.all").revision == 1
        assert reopened.user(CLIENT)["balance"] == 12345


def test_application_admission_serialized_against_committing_pause(db, cfg):
    bid = create_bot(db, "clicker")
    with closing(DB(db.path)) as second, ThreadPoolExecutor(max_workers=1) as pool:
        ready = Event()

        def apply():
            ready.set()
            with pytest.raises(p.AdmissionClosed):
                p.submit_application(second, "tgrass", bid, CLIENT, 100)

        with db.tx():
            set_value(db, cfg, "tgrass.all", 0)
            pending = pool.submit(apply)
            assert ready.wait(timeout=5)
        pending.result(timeout=5)
    assert db.tgrass(bid) is None


async def test_invoice_admission_record_is_transactional_and_network_is_outside_lock(db, cfg):
    # Exercise the actual invoice service with a tiny admission adapter, not Telegram.
    did = db.create_draft(CLIENT, "clicker", "fixture", "fixture_bot", "Fixture")
    payload = f"create:{did}"
    calls = []

    def quote(uid, requested):
        assert db.conn.in_transaction and uid == CLIENT and requested == payload
        return (22500, "") if p.allowed(db, "orders", "clicker") else (None, "paused")

    async def create_invoice(amount, **kwargs):
        assert not db.conn.in_transaction
        calls.append(kwargs["order_id"])
        return {"id": "fixture-invoice", "pay_url": "https://example.invalid"}

    ctx = SimpleNamespace(db=db, expected_amount=quote, price=lambda key: 85)
    svc = LavePayService(ctx, SimpleNamespace(create_invoice=create_invoice))
    row = await svc.create(CLIENT, payload, "Fixture order")
    assert row["status"] == "active" and row["amount"] == 22500
    set_value(db, cfg, "orders.all", 0)
    with pytest.raises(ValueError):
        await svc.create(CLIENT, payload, "Fixture order")
    assert len(calls) == 1 and db.scalar("SELECT COUNT(*) FROM lave_invoices") == 1
    assert db.lave_get(row["id"])["status"] == "active"
