"""Mini App authentication, projections and real HTTP requests; no Telegram network."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from contextlib import closing
from functools import partial
from urllib.parse import parse_qsl, urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import miniapp, miniapp_views
from creator.config import Config
from creator.db import DB
from creator.finance_center import current_month
from creator.staff_access import ALL, save_grant

TOKEN = "42:fixture-only"
ORIGIN = "https://mini.example.test"
UID = 10
OTHER = 20
ADMIN = 30
STAMP = 1_800_000_000


def signed(uid=UID, *, stamp=None, token=TOKEN, **extra):
    fields = {"auth_date": str(int(time.time()) if stamp is None else stamp),
              "user": json.dumps({"id": uid, "first_name": "Test"}, separators=(",", ":")), "query_id": "fixture", **extra}
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})


def session_signer():
    """One auth_date per simulated WebApp launch; Telegram initData is immutable in that session."""
    return partial(signed, stamp=int(time.time()))


def test_session_signer_is_stable_across_clock_tick(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: STAMP)
    sign = session_signer()
    raw = sign(ADMIN)
    monkeypatch.setattr(time, "time", lambda: STAMP + 1)
    assert signed(ADMIN) != raw
    assert sign(ADMIN) == raw
    assert miniapp.verify_init_data(raw, TOKEN, now=STAMP + 1) == ADMIN


@pytest.mark.parametrize("uid", [1, UID, 2**52 - 1])
def test_signed_data(uid):
    raw = signed(uid, stamp=STAMP, signature="fixture-signature", start_param="test")
    assert miniapp.verify_init_data(raw, TOKEN, now=STAMP) == uid
    assert miniapp.verify_init_data(urlencode(list(reversed(parse_qsl(raw)))), TOKEN, now=STAMP) == uid


@pytest.mark.parametrize("offset", [-900, -1, 0, 30])
def test_auth_time_bounds(offset):
    assert miniapp.verify_init_data(signed(stamp=STAMP + offset), TOKEN, now=STAMP) == UID


@pytest.mark.parametrize("offset", [-901, 31, -10000, 10000])
def test_auth_expired_and_future(offset):
    with pytest.raises(miniapp.InvalidAuth):
        miniapp.verify_init_data(signed(stamp=STAMP + offset), TOKEN, now=STAMP)


@pytest.mark.parametrize("uid", [0, -1, True, 2**52, "10", None, 1.5, [], {}])
def test_invalid_uid(uid):
    with pytest.raises(miniapp.InvalidAuth):
        miniapp.verify_init_data(signed(uid, stamp=STAMP), TOKEN, now=STAMP)


@pytest.mark.parametrize("extra", [{"chat_type": "group"}, {"chat_type": "supergroup"}, {"chat_type": "channel"},
                                  {"chat": "{}"}, {"receiver": "{}"}, {"user": '{"id":10,"is_bot":true}'},
                                  {"user": "[]"}, {"user": "{"}, {"auth_date": "-1"}, {"query_id": "a\nb"}])
def test_reject_unsafe_signed_fields(extra):
    with pytest.raises(miniapp.InvalidAuth):
        miniapp.verify_init_data(signed(stamp=STAMP, **extra), TOKEN, now=STAMP)


@pytest.mark.parametrize("change", [lambda raw: raw + "&user=abc", lambda raw: raw + "&hash=abc",
                                    lambda raw: raw + "&bad=%xx", lambda raw: raw.replace("fixture", "tampered"),
                                    lambda raw: "", lambda raw: "x" * (miniapp.MAX_INIT + 1), lambda raw: None])
def test_tampering(change):
    with pytest.raises(miniapp.InvalidAuth):
        miniapp.verify_init_data(change(signed(stamp=STAMP)), TOKEN, now=STAMP)


def test_wrong_bot_token():
    with pytest.raises(miniapp.InvalidAuth):
        miniapp.verify_init_data(signed(stamp=STAMP), "43:other-fixture", now=STAMP)


@pytest.mark.parametrize("url", ["", "http://mini.example.test/miniapp/", "https://localhost/miniapp/",
                                 "https://127.0.0.1/miniapp/", "https://mini.example.test/miniapp/?x=1",
                                 "https://mini.example.test/miniapp/#x", "https://a@mini.example.test/miniapp/",
                                 "https://mini.example.test:8080/miniapp/", "https://mini.example.test/",
                                 "https://mini..test/miniapp/", "https://-mini.test/miniapp/", "https://mini.test/miniapp"])
def test_invalid_public_url(url):
    assert miniapp.public_url(url) == ""


def test_launch_only_ready():
    cfg = Config(miniapp_url=ORIGIN + miniapp.PATH, miniapp_port=8098)
    assert not miniapp.launch_url(cfg, False)
    assert miniapp.launch_url(cfg, True) == ORIGIN + miniapp.PATH
    cfg.miniapp_port = 0
    assert not miniapp.launch_url(cfg, True)


@pytest.fixture
def env(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as db:
        cfg = Config(bot_token=TOKEN, admin_ids={ADMIN}, miniapp_url=ORIGIN + miniapp.PATH, miniapp_port=8098)
        for uid in (UID, OTHER, ADMIN):
            db.upsert_user(uid, f"user{uid}", "Fixture")
        yield db, cfg


def new_bot(db, uid=UID, username="fixture_bot", template="clicker"):
    draft = db.create_draft(uid, template, "fixture-private-token", username, "fixture-private-title")
    return db.materialize_draft(draft, 100)


def project(env, uid, view, **kwargs):
    return miniapp_views.project(*env, uid, {"view": view, **kwargs})["data"]


def test_own_bot_scope_and_allowlisted_fields(env):
    db, _ = env
    mine = new_bot(db)
    other = new_bot(db, OTHER, "other_bot")
    db.conn.execute("UPDATE bots SET last_error='fixture-secret' WHERE id=?", (mine,))
    d = project(env, UID, "bots")
    assert d["total"] == 1 and d["items"][0]["id"] == str(mine)
    assert set(d["items"][0]) == {"id", "username", "template", "status", "hosting", "vip", "for_sale"}
    assert all(x not in json.dumps(d) for x in ("fixture-private", "fixture-secret", "other_bot"))
    assert project(env, UID, "bots", q=str(other))["total"] == 0
    assert project(env, ADMIN, "admin_bots")["total"] == 2


def test_pagination_filters_deleted_and_search(env):
    db, _ = env
    ids = [new_bot(db, username=f"fixture{i}_bot", template="clicker" if i % 2 else "digishop") for i in range(27)]
    db.conn.execute("UPDATE bots SET deleted=1 WHERE id=?", (ids[-1],))
    db.conn.execute("UPDATE bots SET status='running',vip=1 WHERE id=?", (ids[0],))
    assert project(env, UID, "bots")["pages"] == 3
    assert len(project(env, UID, "bots", page=999)["items"]) == 2
    assert project(env, UID, "bots", template="digishop", status="running", flag="vip")["total"] == 1
    assert project(env, UID, "bots", q="@FIXTURE1_BOT")["items"][0]["id"] == str(ids[1])
    assert project(env, UID, "bots", q=str(ids[-1]))["total"] == 0


@pytest.mark.parametrize("view", [
    "admin_home", "admin_bots", "admin_clients", "admin_finance", "admin_networks", "admin_settings",
])
def test_admin_access_denied_for_normal_user(env, view):
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, UID, view)


@pytest.mark.parametrize("body", [{"view": "home", "uid": OTHER}, {"view": "write"}, {"view": []},
                                 {"view": "bots", "page": True}, {"view": "bots", "page": -1},
                                 {"view": "bots", "status": ["running"]}, {"view": "bots", "flag": "injection"},
                                 {"view": "bots", "template": "unknown"}, {"view": "bots", "q": "x" * 66},
                                 {"view": "earnings", "bot_id": 1}, {"view": "earnings", "bot_id": "0"},
                                 {"view": "earnings", "bot_id": str(2**63)}, {"view": "earnings", "period": "1"}])
def test_invalid_request(env, body):
    with pytest.raises(miniapp_views.InvalidRequest):
        miniapp_views.project(*env, UID, body)


def test_access_rechecked_after_ban_and_revocation(env):
    db, cfg = env
    assert project(env, ADMIN, "admin_home")["clients"] == 3
    cfg.admin_ids.clear()
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, ADMIN, "admin_home")
    db.conn.execute("UPDATE users SET banned=1 WHERE id=?", (UID,))
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, UID, "home")
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, 999, "home")


def test_earnings_recipient_and_transfer(env):
    db, _ = env
    bid = new_bot(db)
    assert db.tgrass_credit(bid, 1001, 1, 123)
    assert project(env, UID, "earnings", bot_id=str(bid))["net"] == "1,23 ₽"
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, OTHER, "earnings", bot_id=str(bid))
    db.conn.execute("UPDATE bots SET owner_id=? WHERE id=?", (OTHER, bid))
    assert project(env, OTHER, "earnings", bot_id=str(bid))["net"] == "0 ₽"
    assert project(env, UID, "earnings")["net"] == "1,23 ₽"
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, UID, "earnings", bot_id=str(bid))


def test_catalog_actual_price_and_admission(env):
    db, _ = env
    db.kv_set("price:PRICE_CLICKER", "123")
    item = next(i for i in project(env, UID, "catalog")["items"] if i["key"] == "clicker")
    assert item["price"] == "1,23 ₽" and item["available"]
    db.conn.execute("INSERT INTO platform_config(key,value,revision) VALUES('orders.all',0,1)")
    assert not any(i["available"] for i in project(env, UID, "catalog")["items"])


def test_admin_finance_missing_and_no_mutation(env):
    db, _ = env
    before = db.conn.total_changes
    d = project(env, ADMIN, "admin_finance", month=current_month())
    assert d["net"] is None and d["missing"] == 10 and all(i["amount"] is None for i in d["items"])
    for key in miniapp_views.FIELDS:
        project(env, ADMIN, key)
    assert db.conn.total_changes == before


def test_rate_limiter():
    limit = miniapp.RateLimit()
    for _ in range(miniapp.LIMIT):
        assert limit.accept(UID, 0)
    assert not limit.accept(UID, 1)
    assert limit.accept(UID, miniapp.WINDOW)
    for uid in range(1000, 1000 + miniapp.MAX_TRACKED + 2):
        assert limit.accept(uid, 1)
    assert len(limit.entries) == miniapp.MAX_TRACKED


@pytest.fixture
async def http(env):
    calls = []
    state = {"allowed": True}

    async def gate(uid):
        calls.append(uid)
        return state["allowed"]

    async with TestClient(TestServer(miniapp.make_app(*env, gate))) as client:
        yield client, state, calls


async def request(client, uid=UID, view="home", **kwargs):
    return await client.post("/miniapp/api", json={"init_data": signed(uid), "view": view, **kwargs}, headers={"Origin": ORIGIN})


async def test_real_http_all_routes(http):
    client, _, calls = http
    for view in miniapp_views.FIELDS:
        r = await request(client, ADMIN, view)
        assert r.status == 200, await r.text()
        assert (await r.json())["view"] == view
        assert r.headers["Cache-Control"] == "no-store, private"
    assert calls == []
    for name in ("", "app.js", "style.css"):
        r = await client.get("/miniapp/" + name)
        assert r.status == 200 and len(await r.read()) > 100
        assert "frame-ancestors" in r.headers["Content-Security-Policy"]
    assert (await client.get("/miniapp/../config.py")).status == 404
    assert (await client.get("/miniapp/api")).status == 405


async def test_http_gate_every_request(http):
    client, state, calls = http
    assert (await request(client)).status == 200
    state["allowed"] = False
    assert (await request(client, view="bots")).status == 403
    assert calls == [UID, UID]
    assert (await request(client, ADMIN, "admin_home")).status == 200


async def test_http_scope_and_bad_auth(http):
    client, _, _ = http
    assert (await request(client, view="admin_finance")).status == 403
    assert (await request(client, view="earnings", bot_id="999")).status == 403
    assert (await request(client, view="home", uid_override=ADMIN)).status == 400
    for raw in ("", signed(ADMIN, token="wrong"), signed(ADMIN, stamp=int(time.time()) - 901)):
        r = await client.post("/miniapp/api", json={"init_data": raw, "view": "admin_home"}, headers={"Origin": ORIGIN})
        assert r.status == 401


async def test_http_wrong_origin_body_and_method(http):
    client, _, _ = http
    for origin in ("https://evil.example.test", "null", ""):
        assert (await client.post("/miniapp/api", json={"init_data": signed()}, headers={"Origin": origin})).status == 403
    assert (await client.post("/miniapp/api", data="{}", headers={"Origin": ORIGIN})).status == 403
    assert (await client.post("/miniapp/api", json=[], headers={"Origin": ORIGIN})).status == 400
    malformed = await client.post("/miniapp/api", data="{", headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    assert malformed.status == 400
    assert (await client.post("/miniapp/api", json={"init_data": "x" * 30000}, headers={"Origin": ORIGIN})).status == 413
    assert (await client.options("/miniapp/api")).status == 405



def test_delegated_staff_not_web_admin(env):
    db, cfg = env
    save_grant(db, cfg, ADMIN, UID, ALL, 0, None)
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, UID, "admin_home")
    assert project(env, UID, "home")["total"] == 0


async def test_gate_error_fails_closed(env):
    async def gate(uid):
        raise RuntimeError("fixture-secret-not-in-response")

    async with TestClient(TestServer(miniapp.make_app(*env, gate))) as client:
        resp = await request(client)
        assert resp.status == 403
        assert "fixture-secret" not in await resp.text()


async def test_ban_during_gate_check(env):
    db, cfg = env

    async def gate(uid):
        db.conn.execute("UPDATE users SET banned=1 WHERE id=?", (uid,))
        return True

    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate))) as client:
        assert (await request(client)).status == 403


async def test_real_http_rate_limit(http):
    client, _, _ = http
    for _ in range(miniapp.LIMIT):
        assert (await request(client)).status == 200
    assert (await request(client)).status == 429
    assert (await request(client, OTHER)).status == 200


async def test_invalid_port_or_missing_assets(env, monkeypatch, tmp_path):
    db, cfg = env

    async def gate(uid):
        return True

    cfg.miniapp_port = 0
    with pytest.raises(ValueError):
        await miniapp.start(db, cfg, gate)
    cfg.miniapp_port = 8098
    monkeypatch.setattr(miniapp, "ASSETS", tmp_path)
    with pytest.raises(FileNotFoundError):
        miniapp.make_app(db, cfg, gate)


def test_control_center_counts_and_filters(env):
    db, _ = env
    ids = [new_bot(db, username=f"fixture{i}_bot") for i in range(10)]
    db.conn.execute("UPDATE bots SET status='error',hosting_balance=0,last_error='fixture-secret' WHERE id<=?", (ids[6],))
    db.conn.execute("UPDATE bots SET deleted=1 WHERE id=?", (ids[0],))
    db.conn.execute("UPDATE bots SET status='running' WHERE id=?", (ids[8],))
    db.conn.execute("UPDATE bots SET vip=1 WHERE id=?", (ids[1],))
    db.conn.execute("INSERT INTO crm_clients VALUES(?,?,?,?)", (UID, "priority", 1, 1))
    db.conn.execute("INSERT INTO crm_clients VALUES(?,?,?,?)", (OTHER, "followup", 0, 1))
    db.conn.execute("UPDATE users SET banned=1 WHERE id=?", (OTHER,))
    db.conn.execute("INSERT INTO bot_runtime_jobs(source_key,bot_id,action,created_at) VALUES('fixture-job',?,'start',1)",
                    (ids[1],))
    db.conn.execute("INSERT INTO bot_runtime_jobs(source_key,bot_id,action,created_at,completed_at) "
                    "VALUES('fixture-done',?,'sync',1,2)", (ids[1],))
    before = db.conn.total_changes
    d = project(env, ADMIN, "admin_home")
    assert (d["clients"], d["total"], d["running"], d["errors"], d["queue"], d["empty_hosting"]) == (3, 9, 1, 6, 1, 6)
    assert d["crm"] == {"priority": 1, "followup": 1, "paused": 1, "banned": 1}
    assert [b["id"] for b in d["error_bots"]] == [str(i) for i in reversed(ids[2:7])]
    assert "fixture-secret" not in json.dumps(d) and "fixture-private" not in json.dumps(d)
    assert d["errors"] == project(env, ADMIN, "admin_bots", status="error")["total"]
    assert d["empty_hosting"] == project(env, ADMIN, "admin_bots", flag="empty")["total"]
    for key in ("priority", "followup"):
        assert d["crm"][key] == project(env, ADMIN, "admin_clients", stage=key)["total"]
    for key in ("paused", "banned"):
        assert d["crm"][key] == project(env, ADMIN, "admin_clients", flag=key)["total"]
    assert db.conn.total_changes == before


def test_control_center_financial_signals(env):
    db, _ = env
    stamp = int(time.time())
    db.conn.execute("UPDATE users SET balance=12345 WHERE id=?", (UID,))
    db.conn.execute("INSERT INTO withdrawal_requests(user_id,amount,fee,net,method,details,created_at) "
                    "VALUES(?,1000,100,900,'card','fixture-private-details',?)", (UID, stamp - 4 * 86400))
    db.conn.execute("INSERT INTO lave_invoices(id,invoice_id,user_id,payload,amount,usd,status,pay_url,created_at) "
                    "VALUES(42,'fixture-private-invoice',?,'fixture-private-payload',200,'1','received',"
                    "'fixture-private-url',?)", (UID, stamp - 7200))
    db.conn.execute("INSERT INTO payment_jobs(local_id,received_at) VALUES(42,?),(43,?)", (stamp - 7200, stamp))
    db.conn.execute("INSERT INTO boostly_rewards(tg_user_id,task_id,reward_kop,status,confirmed_at,eligible_at,updated_at) "
                    "VALUES(99,'fixture-private-task',50,'review',1,1,1)")
    before = db.conn.total_changes
    d = project(env, ADMIN, "admin_home")
    assert d["finance"] == {"reserve": "133,45 ₽", "pending_withdrawals": 1, "pending_net": "9 ₽",
                             "delayed_withdrawals": 1, "received_payments": 2, "delayed_payments": 1,
                             "payment_inconsistencies": 1, "boostly_review": 1}
    assert project(env, ADMIN, "admin_finance")["signals"] == d["finance"]
    assert "fixture-private" not in json.dumps(d)
    assert db.conn.total_changes == before


def test_control_center_empty_and_access(env):
    db, cfg = env
    d = project(env, ADMIN, "admin_home")
    assert d["total"] == d["errors"] == d["queue"] == d["empty_hosting"] == 0
    assert d["error_bots"] == [] and all(n == 0 for n in d["crm"].values())
    assert d["finance"]["reserve"] == "0 ₽" and d["finance"]["pending_withdrawals"] == 0
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, UID, "admin_home")
    cfg.admin_ids.clear()
    with pytest.raises(miniapp_views.AccessDenied):
        project(env, ADMIN, "admin_home")
    assert db.scalar("SELECT COUNT(*) FROM users") == 3


async def test_runtime_creator_name_is_escaped_in_all_slots(env):
    from types import SimpleNamespace

    from deploy.update_release import matches_asset

    async def gate(uid):
        return True

    profile = SimpleNamespace(first_name='Stars <i> & Co', username='private_fixture')
    app = miniapp.make_app(*env, gate, profile=profile)
    async with TestClient(TestServer(app)) as client:
        response = await client.get('/miniapp/')
        assert response.status == 200
        body = await response.read()
        escaped = b'Stars &lt;i&gt; &amp; Co'
        assert body.count(escaped) == 5
        assert b'DDDC' not in body and b'private_fixture' not in body and TOKEN.encode() not in body
        path = miniapp.ASSETS / 'index.html'
        assert matches_asset(path, body)
        assert not matches_asset(path, body + b'bad')
        assert not matches_asset(path, body.replace(escaped, b'<script>'))
        assert not matches_asset(path, body.replace(escaped, b'Other', 1))


async def test_telegram_name_refresh_is_cached_and_survives_failure():
    from types import SimpleNamespace

    calls = []

    async def refresh():
        calls.append(True)
        if len(calls) > 1:
            raise TimeoutError
        return SimpleNamespace(first_name='Новое имя ⭐')

    title = miniapp.CreatorTitle(SimpleNamespace(first_name='Мой бот'), refresh)
    assert await title.get() == 'Мой бот' and not calls
    title.next_check = 0
    assert await title.get() == 'Новое имя ⭐'
    assert await title.get() == 'Новое имя ⭐' and len(calls) == 1
    title.next_check = 0
    assert await title.get() == 'Новое имя ⭐' and len(calls) == 2
    assert await miniapp.CreatorTitle(None, None).get() == 'Креатор'
