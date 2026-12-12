"""Pure SQLite permission, migration, concurrency, projection and draft tests."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from creator import staff_access as a
from creator import staff_views as v
from creator.config import Config
from creator.db import DB

NOW = 1_797_000_000
ROOT = 10
STAFF = 20
CLIENT = 30


@pytest.fixture
def db(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as obj:
        obj.upsert_user(ROOT, "root", "Root")
        obj.upsert_user(STAFF, "staff", "Staff")
        obj.upsert_user(CLIENT, "client", "Private Full Name")
        yield obj


@pytest.fixture
def cfg():
    return Config(admin_ids={ROOT, 11}, withdraw_approver_id=12)


def grant(db, cfg, mask=a.SUPPORT, rev=0, until=None, actor=ROOT, uid=STAFF):
    return a.save_grant(db, cfg, actor, uid, mask, rev, until, ts=NOW)


@pytest.mark.parametrize("uid", ["", "0", "-1", "+1", "01", "1.1", " 1", "١٢", str(a.MAX_ID + 1), "9" * 200])
def test_invalid_uid(uid):
    assert a.parse_uid(uid) is None


def test_uid_boundaries():
    assert a.parse_uid("1") == 1
    assert a.parse_uid(str(a.MAX_ID)) == a.MAX_ID


def test_grant_read_only_permissions_and_config_unchanged(db, cfg):
    assert a.effective_mask(db, cfg, STAFF, ts=NOW) == 0
    before = db.user(STAFF)["balance"]
    item = grant(db, cfg, a.SUPPORT | a.FINANCE, until=NOW + 86400)
    assert item.revision == 1 and item.updated_by == ROOT
    assert a.effective_mask(db, cfg, STAFF, ts=NOW) == a.SUPPORT | a.FINANCE
    assert cfg.admin_ids == {ROOT, 11} and cfg.approver == 12
    assert db.user(STAFF)["balance"] == before
    log = db.one("SELECT * FROM admin_actions")
    assert (log["admin_id"], log["action"], log["target"]) == (ROOT, "staff_access", str(STAFF))
    assert log["detail"] == f"mask=0->5;rev=1;until={NOW + 86400};prev=0"


@pytest.mark.parametrize("actor,uid", [(STAFF, CLIENT), (ROOT, ROOT), (ROOT, 11), (ROOT, 12), (ROOT, 404)])
def test_actor_target_restrictions(db, cfg, actor, uid):
    with pytest.raises(a.GrantError):
        grant(db, cfg, actor=actor, uid=uid)
    assert db.scalar("SELECT COUNT(*) FROM staff_grants") == 0
    assert db.admin_actions_count() == 0


@pytest.mark.parametrize("mask", [-1, 16, 200, True, 1.5, "1", None])
def test_invalid_masks(db, cfg, mask):
    with pytest.raises(a.GrantError):
        grant(db, cfg, mask)


@pytest.mark.parametrize("until", [NOW - 1, NOW, NOW + 30 * 86400 + 1, True, 1.2, "tomorrow"])
def test_invalid_expiries(db, cfg, until):
    with pytest.raises(a.GrantError):
        grant(db, cfg, until=until)


def test_expiration_and_ban_fail_closed(db, cfg):
    grant(db, cfg, until=NOW + 1)
    assert a.effective_mask(db, cfg, STAFF, ts=NOW) == a.SUPPORT
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW + 1)
    db.set_banned(STAFF, True)
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW)
    with pytest.raises(a.GrantError):
        grant(db, cfg, a.ALL, rev=1)
    assert grant(db, cfg, 0, rev=1).revision == 2  # root may revoke banned staff
    db.set_banned(STAFF, False)
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW)


def test_reserved_role_suppressed(db, cfg):
    grant(db, cfg, a.ALL)
    cfg.admin_ids.add(STAFF)
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW)
    cfg.admin_ids.remove(STAFF)
    cfg.withdraw_approver_id = STAFF
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW)


def test_revocation_retains_revision_and_audit(db, cfg):
    old = grant(db, cfg, a.OPERATIONS)
    revoked = grant(db, cfg, 0, rev=old.revision)
    assert revoked.mask == 0 and revoked.revision == 2 and revoked.expires_at is None
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW)
    with pytest.raises(a.StaleGrant):
        grant(db, cfg, a.OPERATIONS, rev=old.revision)
    assert grant(db, cfg, a.OPERATIONS, rev=2).revision == 3
    assert db.admin_actions_count() == 3


def test_noop_and_unknown_revocation(db, cfg):
    assert grant(db, cfg, 0).revision == 0
    assert db.admin_actions_count() == 0
    assert grant(db, cfg).revision == 1
    assert grant(db, cfg, rev=1).revision == 1
    assert db.admin_actions_count() == 1


def test_missing_user_denied_even_with_stored_grant(db, cfg):
    grant(db, cfg)
    with db.tx() as c:
        c.execute("DELETE FROM users WHERE id=?", (STAFF,))
    assert not a.effective_mask(db, cfg, STAFF, ts=NOW)
    assert grant(db, cfg, 0, rev=1).revision == 2


def test_removed_root_cannot_confirm(db, cfg):
    draft = a.new_draft(a.get_grant(db, STAFF), NOW)
    draft = a.edit_draft(draft, draft.nonce, "preset_finance", NOW)
    cfg.admin_ids.remove(ROOT)
    with pytest.raises(a.GrantError):
        a.confirm_draft(db, cfg, ROOT, draft, draft.nonce, ts=NOW)


def test_rollback_on_audit_failure(db, cfg):
    with db.tx() as c:
        c.execute("CREATE TRIGGER reject_staff BEFORE INSERT ON admin_actions "
                  "WHEN NEW.action='staff_access' BEGIN SELECT RAISE(ABORT,'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        grant(db, cfg)
    assert a.get_grant(db, STAFF).revision == 0
    assert not db.admin_actions_count()


def test_competing_writers_only_one_commits(db, cfg):
    def run(mask):
        with closing(DB(db.path)) as conn:
            try:
                return grant(conn, cfg, mask).mask
            except a.StaleGrant:
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, (a.SUPPORT, a.FINANCE)))
    assert results.count(None) == 1
    assert a.get_grant(db, STAFF).mask in results
    assert db.admin_actions_count() == 1


def test_migration_idempotent_and_preserves_old_data(db, cfg):
    db.change_balance(CLIENT, 2300, "topup")
    with db.tx() as c:
        c.execute("DROP TABLE staff_grants")  # simulate pre-stage database
    with closing(DB(db.path)) as reopened:
        assert a.get_grant(reopened, STAFF).revision == 0
        assert reopened.user(CLIENT)["balance"] == 2300
        grant(reopened, cfg)
        a.ensure_schema(reopened)
        assert a.effective_mask(reopened, cfg, STAFF, ts=NOW) == a.SUPPORT
    assert a.get_grant(db, STAFF).revision == 1


def test_draft_nonce_rotation_and_exact_confirmation(db, cfg):
    initial = a.new_draft(a.get_grant(db, STAFF), NOW)
    assert initial.mask == 0 and initial.expires_at == NOW + 7 * 86400
    draft = a.edit_draft(initial, initial.nonce, "preset_support", NOW)
    combined = a.edit_draft(draft, draft.nonce, "toggle_8", NOW + 1)
    assert combined.mask == a.SUPPORT | a.ANALYTICS and combined.deadline == initial.deadline
    assert combined.nonce != draft.nonce != initial.nonce
    with pytest.raises(a.StaleGrant):
        a.confirm_draft(db, cfg, ROOT, combined, draft.nonce, ts=NOW + 1)
    assert a.get_grant(db, STAFF).revision == 0
    assert a.confirm_draft(db, cfg, ROOT, combined, combined.nonce, ts=NOW + 1).mask == 9
    with pytest.raises(a.StaleGrant):
        a.confirm_draft(db, cfg, ROOT, combined, combined.nonce, ts=NOW + 2)


def test_draft_duration_and_expiration(db, cfg):
    draft = a.new_draft(a.get_grant(db, STAFF), NOW)
    draft = a.edit_draft(draft, draft.nonce, "preset_ops", NOW)
    draft = a.edit_draft(draft, draft.nonce, "duration_forever", NOW + 1)
    assert draft.expires_at is None
    with pytest.raises(a.StaleGrant):
        a.confirm_draft(db, cfg, ROOT, draft, draft.nonce, ts=draft.deadline)
    with pytest.raises(a.GrantError):
        a.edit_draft(draft, draft.nonce, "toggle_16", NOW)
    grant(db, cfg, a.ANALYTICS, until=NOW + 1)
    expired = a.new_draft(a.get_grant(db, STAFF), NOW + 1)
    assert expired.mask == 0 and expired.revision == 1


def test_stale_draft_cannot_overwrite_another_admin(db, cfg):
    draft = a.new_draft(a.get_grant(db, STAFF), NOW)
    draft = a.edit_draft(draft, draft.nonce, "preset_ops", NOW)
    grant(db, cfg, a.FINANCE, actor=11)
    with pytest.raises(a.StaleGrant):
        a.confirm_draft(db, cfg, ROOT, draft, draft.nonce, ts=NOW)
    assert a.effective_mask(db, cfg, STAFF, ts=NOW) == a.FINANCE


@pytest.mark.parametrize("route,bit", [
    ("staff:users:0:all", a.SUPPORT), ("staff:users:9:banned", a.SUPPORT), ("staff:user:30", a.SUPPORT),
    ("staff:find:users", a.SUPPORT), ("staff:bots:0:error", a.OPERATIONS), ("staff:bot:1", a.OPERATIONS),
    ("staff:find:bots", a.OPERATIONS), ("staff:finance:0", a.FINANCE), ("staff:finance:7", a.FINANCE),
    ("staff:finance:30", a.FINANCE), ("staff:analytics", a.ANALYTICS),
])
def test_explicit_route_permissions(route, bit):
    parsed = a.parse_route(route)
    assert parsed.permission == bit
    assert a.allowed(bit, parsed) and a.allowed(a.ALL, parsed)
    assert not a.allowed(a.ALL ^ bit, parsed) and not a.allowed(0, parsed)


@pytest.mark.parametrize("route", [None, "staff:home:x", "staff:bot:1:del", "staff:users:0:unknown", "staff:bot:-1",
                                   "staff:bots:9999999:all", "staff:finance:31", "staff:find:fin", "a:main", "ik:home",
                                   "a:staff:0", "staff:users:0:all:extra", "staff:bot:4503599627370496", "staff:unknown"])
def test_unknown_route_denied(route):
    assert a.parse_route(route) is None and not a.allowed(a.ALL, a.parse_route(route))


def test_home_requires_at_least_one_permission():
    route = a.parse_route("staff:home")
    assert a.allowed(a.SUPPORT, route) and not a.allowed(0, route)
    assert not a.allowed(16, route)


def seed_bots(db, count=20):
    with db.tx() as c:
        for i in range(count):
            c.execute("INSERT INTO bots(owner_id,template,token,username,status,desired,hosting_balance,last_error,created_at,"
                      "deleted) VALUES(?,?,?,?,?,?,?,?,?,?)", (CLIENT, "clicker", f"secret-{i}", f"bot_{i}",
                      "error" if i % 2 else "running", 1, 1000000, "sensitive error", NOW, int(i == 0)))


def test_catalog_projects_only_required_fields(db):
    seed_bots(db)
    bots = v.catalog(db, "bots", 99, "all")
    assert (bots.total, bots.page, bots.pages, len(bots.rows)) == (19, 2, 3, 3)
    assert set(bots.rows[0].keys()) == {"id", "username", "template", "status", "desired"}
    assert v.catalog(db, "bots", 0, "error").total == 10
    assert v.record(db, "bots", 1) is None  # deleted bot
    users = v.catalog(db, "users", 0, "all")
    assert set(users.rows[0].keys()) == {"id", "username", "banned", "bots"}
    assert v.record(db, "users", CLIENT)["bots"] == 19
    assert v.record(db, "users", 999) is None
    assert "secret" not in repr(dict(v.record(db, "bots", 2)))


def test_catalog_search_filters_and_aggregates(db):
    seed_bots(db, 3)
    db.set_banned(CLIENT, True)
    assert v.catalog(db, "users", 0, "banned").total == 1
    assert v.catalog(db, "users", 0, "active").total == 2
    assert v.lookup(db, "bots", "@BOT_1")[0]["id"] == 2
    assert v.lookup(db, "users", str(CLIENT))[0]["id"] == CLIENT
    assert not v.lookup(db, "bots", "@bot_0")  # deleted
    total, banned, groups = v.analytics(db)
    assert (total, banned, sum(row["n"] for row in groups)) == (3, 1, 2)
    with pytest.raises(ValueError):
        v.lookup(db, "users", "' OR 1=1 --")
    with pytest.raises(ValueError):
        v.catalog(db, "users", 0, "1=1")


def test_grant_page_clamps_and_includes_revocations(db, cfg):
    for i in range(100, 110):
        db.upsert_user(i, None, "Staff")
        grant(db, cfg, uid=i)
    grant(db, cfg, 0, rev=1, uid=100)
    page = a.grant_page(db, 99)
    assert (page.total, page.page, page.pages) == (10, 1, 2)
    assert any(row["user_id"] == 100 and not row["mask"] for row in page.rows)
