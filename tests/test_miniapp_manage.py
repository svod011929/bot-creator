"""Web mutations: real HTTP, existing transactions and one-time confirmations."""
from __future__ import annotations

from urllib.parse import parse_qsl, urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import crm, miniapp, miniapp_manage, platform_config
from creator.staff_access import ALL, save_grant
from tests.test_miniapp import ADMIN, ORIGIN, OTHER, UID, env, signed  # noqa: F401


@pytest.fixture
async def web(env):  # noqa: F811
    async def gate(uid):
        return True

    async with TestClient(TestServer(miniapp.make_app(*env, gate))) as client:
        yield client


async def post(client, raw, op, **fields):
    return await client.post("/miniapp/manage", json={"init_data": raw, "op": op, **fields}, headers={"Origin": ORIGIN})


async def preview(client, raw, kind="policy", target="orders.all", revision=0, action="off", value=""):
    response = await post(client, raw, "preview", kind=kind, target=target, revision=revision, action=action, value=value)
    assert response.status == 200, await response.text()
    return await response.json()


@pytest.mark.parametrize("key", sorted(platform_config.KEYS))
async def test_every_policy_preview_confirm(env, web, key):  # noqa: F811
    db, _ = env
    raw = signed(ADMIN)
    result = await preview(web, raw, target=key)
    assert platform_config.get(db, key).value is None
    response = await post(web, raw, "confirm", nonce=result["nonce"])
    assert response.status == 200
    assert platform_config.get(db, key).value == 0
    assert db.scalar("SELECT COUNT(*) FROM platform_config_history") == 1
    assert db.scalar("SELECT COUNT(*) FROM admin_actions") == 1
    assert (await post(web, raw, "confirm", nonce=result["nonce"])).status == 409
    assert db.scalar("SELECT COUNT(*) FROM platform_config_history") == 1


@pytest.mark.parametrize("action,value", [("stage", "priority"), ("orders", "1"), ("note", "technical")])
async def test_crm_changes(env, web, action, value):  # noqa: F811
    db, _ = env
    raw = signed(ADMIN)
    result = await preview(web, raw, "crm", str(UID), 0, action, value)
    assert crm.profile(db, UID).revision == 0
    assert (await post(web, raw, "confirm", nonce=result["nonce"])).status == 200
    assert crm.profile(db, UID).revision == 1
    response = await post(web, raw, "inspect", kind="crm", target=str(UID))
    data = await response.json()
    assert response.status == 200 and data["history"][0]["new"] != "—"
    assert db.scalar("SELECT COUNT(*) FROM crm_history") == 1


async def test_global_deny_and_undo(env, web):  # noqa: F811
    db, cfg = env
    raw = signed(ADMIN)
    platform_config.change(db, cfg, ADMIN, "orders.all", 0, 0)
    p = await preview(web, raw, target="orders.clicker", action="on")
    assert (await post(web, raw, "confirm", nonce=p["nonce"])).status == 200
    r = await post(web, raw, "inspect", kind="policy", target="orders.clicker")
    d = await r.json()
    assert d["current"] == "Разрешено" and d["effective"] == "Пауза"
    p = await preview(web, raw, target="orders.clicker", revision=1, action="undo")
    assert (await post(web, raw, "confirm", nonce=p["nonce"])).status == 200
    assert platform_config.get(db, "orders.clicker").value is None


async def test_access_and_revocation(env, web):  # noqa: F811
    db, cfg = env
    save_grant(db, cfg, ADMIN, UID, ALL, 0, None)
    for uid in (UID, OTHER):
        assert (await post(web, signed(uid), "inspect", kind="policy", target="orders.all")).status == 403
    raw = signed(ADMIN)
    p = await preview(web, raw)
    cfg.admin_ids.clear()
    assert (await post(web, raw, "confirm", nonce=p["nonce"])).status == 403
    assert platform_config.get(db, "orders.all").value is None


async def test_session_binding_and_cancel(env, web):  # noqa: F811
    db, _ = env
    raw = signed(ADMIN)
    p = await preview(web, raw)
    other = signed(ADMIN, query_id="another")
    assert (await post(web, other, "confirm", nonce=p["nonce"])).status == 409
    assert (await post(web, raw, "cancel", nonce=p["nonce"])).status == 200
    assert (await post(web, raw, "confirm", nonce=p["nonce"])).status == 409
    assert platform_config.get(db, "orders.all").value is None


async def test_stale_preview_and_confirm(env, web):  # noqa: F811
    db, cfg = env
    raw = signed(ADMIN)
    p = await preview(web, raw)
    platform_config.change(db, cfg, ADMIN, "orders.all", 1, 0)
    assert (await post(web, raw, "confirm", nonce=p["nonce"])).status == 409
    assert platform_config.get(db, "orders.all").value == 1
    r = await post(web, raw, "preview", kind="policy", target="orders.all", revision=0, action="off", value="")
    assert r.status == 409


async def test_expiry_and_replaced_nonce(env, web, monkeypatch):  # noqa: F811
    db, _ = env
    raw = signed(ADMIN)
    p = await preview(web, raw)
    q = await preview(web, raw, target="tgrass.all")
    assert (await post(web, raw, "confirm", nonce=p["nonce"])).status == 409
    clock = miniapp_manage.time.monotonic()
    monkeypatch.setattr(miniapp_manage, "TTL", 0)
    # Expire the original pending item without changing the event loop clock.
    manager = miniapp_manage.Manager()
    manager.handle(*env, ADMIN, {"op": "preview", "kind": "policy", "target": "orders.all",
                                 "revision": 0, "action": "off", "value": ""}, "fixture")
    assert manager.pending[ADMIN].expires >= clock
    with pytest.raises(miniapp_manage.Conflict):
        manager.handle(*env, ADMIN, {"op": "confirm", "nonce": manager.pending[ADMIN].draft.nonce}, "fixture")
    assert (await post(web, raw, "cancel", nonce=q["nonce"])).status == 200
    assert platform_config.get(db, "orders.all").value is None


@pytest.mark.parametrize("body", [{"op": "inspect", "kind": "policy", "target": "price:VIP_PRICE"},
                                  {"op": "inspect", "kind": "crm", "target": "0"},
                                  {"op": "inspect", "kind": "crm", "target": "1", "uid": ADMIN},
                                  {"op": "confirm", "nonce": []}, {"op": "confirm", "nonce": "ю"},
                                  {"op": "preview", "kind": "policy", "target": "orders.all", "revision": True,
                                   "action": "off", "value": ""}])
async def test_invalid_shapes(web, body):
    assert (await post(web, signed(ADMIN), **body)).status in (400, 409)


async def test_auth_origin_and_no_write_through_read_route(web):
    raw = signed(ADMIN)
    wrong = await web.post("/miniapp/manage", json={"init_data": raw, "op": "confirm", "nonce": "x"},
                           headers={"Origin": "https://evil.example.test"})
    assert wrong.status == 403
    parts = dict(parse_qsl(raw))
    parts["hash"] = "0" * 64
    assert (await post(web, urlencode(parts), "confirm", nonce="x")).status == 401
    r = await web.post("/miniapp/api", json={"init_data": raw, "view": "admin_settings", "op": "confirm"},
                       headers={"Origin": ORIGIN})
    assert r.status == 400
