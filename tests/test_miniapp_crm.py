"""CRM Center: bounded projections, existing CRM mutations, real HTTP access."""
from __future__ import annotations

import json
from contextlib import closing

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import crm, miniapp, miniapp_manage, miniapp_views, platform_config
from creator.config import Config
from creator.db import DB
from creator.staff_access import ALL, save_grant
from tests.test_miniapp import ADMIN, ORIGIN, OTHER, TOKEN, UID, new_bot, session_signer


@pytest.fixture
def env(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as db:
        cfg = Config(bot_token=TOKEN, admin_ids={ADMIN}, miniapp_url=ORIGIN + miniapp.PATH, miniapp_port=8098)
        for uid in (UID, OTHER, ADMIN):
            db.upsert_user(uid, f"user{uid}", "Анна-Фикстура" if uid == UID else "Private fixture name")
        yield db, cfg


@pytest.fixture
async def web(env):
    async def gate(uid):
        return True

    async with TestClient(TestServer(miniapp.make_app(*env, gate))) as client:
        yield client, session_signer()


def catalogue(env, **fields):
    return miniapp_views.project(*env, ADMIN, {"view": "admin_clients", **fields})["data"]


def profile(env, target=UID, page=0):
    return miniapp_manage.Manager().handle(*env, ADMIN, {"op": "crm_profile", "target": str(target), "page": page}, "test")


async def post(web, actor=ADMIN, **body):
    client, sign = web
    return await client.post("/miniapp/manage", json={"init_data": sign(actor), **body}, headers={"Origin": ORIGIN})


def test_segments_combine_and_exclude_deleted(env):
    db, cfg = env
    good = new_bot(db, UID, "good_fixture")
    bad = new_bot(db, UID, "bad_fixture")
    deleted = new_bot(db, OTHER, "deleted_fixture")
    db.update_bot(good, status="running", vip=1)
    db.update_bot(bad, status="error")
    db.update_bot(deleted, status="error", vip=1, deleted=1)
    crm.change(db, cfg, ADMIN, UID, "stage", "priority", 0)
    for flag in ("withbots", "errors", "vip"):
        result = catalogue(env, stage="priority", flag=flag, q="АННА")
        assert result["total"] == 1
        row = result["items"][0]
        assert (row["id"], row["bots"], row["running"], row["errors"], row["vip"]) == (str(UID), 2, 1, 1, 1)
    assert {row["id"] for row in catalogue(env, flag="withoutbots")["items"]} == {str(OTHER), str(ADMIN)}
    assert not catalogue(env, flag="errors", q=str(OTHER))["items"]
    # The Telegram CRM remains on its original projection and filters.
    assert "running" not in crm.clients(db).rows[0].keys()
    with pytest.raises(crm.CRMError):
        crm.clients(db, flag="vip")


def test_catalogue_page_bounds_and_empty(env):
    db, _ = env
    for uid in range(100, 120):
        db.upsert_user(uid, f"client{uid}", "Fixture")
    data = catalogue(env, flag="withoutbots", page=999999)
    assert data["total"] == 23 and data["page"] == 2 and len(data["items"]) == 7
    assert catalogue(env, q="nonexistent")["total"] == 0


def test_profile_read_only_redacted_current_portfolio(env):
    db, _ = env
    ids = [new_bot(db, UID, f"bot{i}") for i in range(7)]
    foreign = new_bot(db, OTHER, "foreign_fixture")
    db.update_bot(ids[0], status="running", vip=1, hosting_balance=450)
    db.update_bot(ids[1], status="error", hosting_balance=50)
    db.update_bot(ids[2], owner_id=OTHER)
    db.update_bot(ids[3], deleted=1)
    db.update_bot(foreign, status="error")
    db.conn.execute("UPDATE users SET balance=987654,full_name='private name' WHERE id=?", (UID,))
    before = db.conn.total_changes
    d = profile(env)
    assert d["bots"]["total"] == 5 and d["bots"]["running"] == 1 and d["bots"]["errors"] == 1
    assert d["bots"]["vip"] == 1 and d["bots"]["hosting"] == "8 ₽"
    assert {b["id"] for b in d["bots"]["recent"]} == {str(i) for i in ids if i not in (ids[2], ids[3])}
    assert d["history"]["total"] == 0 and d["last_change"] is None
    encoded = json.dumps(d, ensure_ascii=False)
    assert all(x not in encoded for x in ("private name", "fixture-private", "foreign_fixture", "987654"))
    assert db.conn.total_changes == before


def test_history_pagination_and_revision(env):
    db, cfg = env
    for rev in range(19):
        crm.change(db, cfg, ADMIN, UID, "note", "technical", rev)
    latest = profile(env)
    last = profile(env, page=999999)
    assert latest["revision"] == 19 and latest["history"]["total"] == 19
    assert latest["history"]["pages"] == 3 and latest["history"]["items"][0]["revision"] == 19
    assert last["history"]["page"] == 2 and len(last["history"]["items"]) == 3
    assert last["history"]["items"][-1]["revision"] == 1
    assert latest["last_change"] == latest["history"]["items"][0]["at"]


def test_order_admission_precedence_and_reserved(env):
    db, cfg = env
    platform_config.change(db, cfg, ADMIN, "orders.clicker", 0, 0)
    d = profile(env)
    assert d["global_orders"] and sum(t["allowed"] for t in d["templates"]) == 4
    crm.change(db, cfg, ADMIN, UID, "orders", "1", 0)
    d = profile(env)
    assert d["paused"] and not any(t["allowed"] for t in d["templates"])
    assert any(o["action"] == "orders" and o["value"] == "0" for o in d["options"])
    crm.change(db, cfg, ADMIN, UID, "orders", "0", 1)
    platform_config.change(db, cfg, ADMIN, "orders.all", 0, 0)
    assert not any(t["allowed"] for t in profile(env)["templates"])
    assert not any(o["action"] == "orders" for o in profile(env, ADMIN)["options"])
    cfg.withdraw_approver_id = OTHER
    assert profile(env, OTHER)["protected"]
    assert not any(o["action"] == "orders" for o in profile(env, OTHER)["options"])
    db.conn.execute("UPDATE users SET banned=1 WHERE id=?", (UID,))
    assert profile(env)["banned"]


@pytest.mark.parametrize("body", [{"target": "0", "page": 0}, {"target": "10", "page": True},
                                  {"target": "10", "page": -1}, {"target": "10", "page": 1000001},
                                  {"target": 10, "page": 0}, {"target": "10", "page": 0, "uid": ADMIN},
                                  {"target": "10"}, {"target": str(2**52), "page": 0}])
async def test_invalid_profile_requests(web, body):
    r = await post(web, op="crm_profile", **body)
    assert r.status == 400


async def test_access_and_revocation(env, web):
    db, cfg = env
    save_grant(db, cfg, ADMIN, UID, ALL, 0, None)
    for uid in (UID, OTHER):
        assert (await post(web, uid, op="crm_profile", target=str(OTHER), page=0)).status == 403
    r = await post(web, op="crm_profile", target=str(UID), page=0)
    assert r.status == 200 and r.headers["Cache-Control"] == "no-store, private"
    assert (await post(web, op="crm_profile", target="999999", page=0)).status == 403
    cfg.admin_ids.clear()
    assert (await post(web, op="crm_profile", target=str(UID), page=0)).status == 403


async def test_edit_profile_shared_telegram_revision_and_single_use(env, web):
    db, cfg = env
    d = await (await post(web, op="crm_profile", target=str(UID), page=0)).json()
    request = {"op": "preview", "kind": "crm", "target": str(UID), "revision": d["revision"],
               "action": "stage", "value": "priority"}
    r = await post(web, **request)
    assert r.status == 200
    nonce = (await r.json())["nonce"]
    crm.change(db, cfg, ADMIN, UID, "note", "contact", 0)
    assert (await post(web, op="confirm", nonce=nonce)).status == 409
    request["revision"] = 1
    r = await post(web, **request)
    assert r.status == 200
    nonce = (await r.json())["nonce"]
    assert (await post(web, op="confirm", nonce=nonce)).status == 200
    assert (await post(web, op="confirm", nonce=nonce)).status == 409
    d = await (await post(web, op="crm_profile", target=str(UID), page=0)).json()
    assert d["stage"] == "Приоритет" and d["revision"] == 2 and d["history"]["total"] == 2
