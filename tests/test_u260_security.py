"""u260: sponsor proxy, shared PiarFlow webhook, payout error texts and small child fixes."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import time

import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import CopyMessage, SendMessage
from aiohttp.test_utils import TestClient, TestServer

from creator.config import Config
from creator.db import DB
from creator.piarflow import PiarFlowError
from creator.sponsor_tasks import STATE, build_app, check_path, start_proxy, stop_proxy
from creator.supervisor import Supervisor
from creator.tgrass import TGrassError
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import OWNER, SLEEPER  # noqa: F401
from tests.test_unsubscribe_webhooks import LINK, USER, add_bot, credit_pf, seed_child, svc  # noqa: F401

TG_KEY = "tg-secret-key"
PF_KEY = "pf-secret-key"


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "c.db")
    yield d
    d.close()


def approve(db, bot_id, tgrass=True, piarflow=True):
    if tgrass:
        db.conn.execute(
            "INSERT INTO tgrass_bots(bot_id,applicant_id,status,mode,api_key,users_at_apply,applied_at) "
            "VALUES(?,?,'approved','factory',?,0,0)", (bot_id, OWNER, TG_KEY))
    if piarflow:
        db.conn.execute(
            "INSERT INTO pf_bots(bot_id,applicant_id,status,mode,api_key,pf_bot_id,users_at_apply,applied_at) "
            "VALUES(?,?,'approved','factory',?,7,0,0)", (bot_id, OWNER, PF_KEY))


class FakeTG:
    def __init__(self, exc=None):
        self.calls, self.exc = [], exc

    async def request(self, method, path, auth, body=None, params=None):
        self.calls.append((method, path, auth, body))
        if self.exc:
            raise self.exc
        return {"offers": [], "path": path}

    async def close(self):
        pass


class FakePF:
    def __init__(self, exc=None):
        self.calls, self.exc = [], exc

    async def request(self, method, path, body=None, params=None, auth=None):
        self.calls.append((method, path, auth, body))
        if self.exc:
            raise self.exc
        return {"sponsors": [], "path": path}

    async def close(self):
        pass


def cfg_for(tmp_path):
    return Config(data_dir=tmp_path, admin_ids=set(), webhook_public_base="https://bnbb.tech")


# ---------- proxy path allowlist ----------
def test_check_path_allowlist_and_traversal():
    assert check_path("tgrass", "offers")[0] == "/offers"
    assert check_path("tgrass", "check")[0] == "/check"
    assert check_path("piarflow", "sponsors")[0] == "/sponsors"
    assert check_path("piarflow", "sponsors/check")[0] == "/sponsors/check"
    assert check_path("tgrass", "new_bot")[1] == 403
    assert check_path("piarflow", "factory/bots")[1] == 403
    assert check_path("tgrass", "../new_bot")[1] == 400
    assert check_path("piarflow", "sponsors/../factory/bots")[1] == 400
    assert check_path("piarflow", "sponsors%2F..")[1] == 400
    assert check_path("boostly", "offers")[1] == 404


async def test_proxy_forwards_allowlisted_with_bot_key(tmp_path, db):
    bot_id = add_bot(db)
    approve(db, bot_id)
    token = db.sponsor_proxy_token(bot_id)
    assert db.sponsor_proxy_token(bot_id) == token  # stable
    app = build_app(cfg_for(tmp_path), db)
    tg, pf = FakeTG(), FakePF()
    app[STATE].clients.update({"tgrass": tg, "piarflow": pf})
    hdr = {"Authorization": f"Bearer {token}"}
    async with TestClient(TestServer(app)) as client:
        r = await client.post("/tgrass/offers", json={"tg_user_id": 1, "bot_id": 999}, headers=hdr)
        assert r.status == 200 and (await r.json())["path"] == "/offers"
        r = await client.post("/piarflow/sponsors/check", json={"user_id": 1}, headers=hdr)
        assert r.status == 200
        r = await client.post("/tgrass/new_bot", json={}, headers=hdr)
        assert r.status == 403 and (await r.json())["reason"] == "path_not_allowed"
        r = await client.post("/piarflow/factory/bots", json={}, headers=hdr)
        assert r.status == 403
        r = await client.post("/tgrass/offers", json={}, headers={"Authorization": "Bearer wrong"})
        assert r.status == 404
        r = await client.post("/tgrass/offers", json={})
        assert r.status == 404
        r = await client.post("/tgrass/offers", data="[1]", headers=hdr)
        assert r.status == 400
    assert tg.calls == [("POST", "/offers", TG_KEY, {"tg_user_id": 1})]  # bot_id stripped
    assert pf.calls == [("POST", "/sponsors/check", PF_KEY, {"user_id": 1})]


async def test_proxy_rejects_not_approved_provider(tmp_path, db):
    bot_id = add_bot(db)
    approve(db, bot_id, tgrass=True, piarflow=False)
    token = db.sponsor_proxy_token(bot_id)
    app = build_app(cfg_for(tmp_path), db)
    pf = FakePF()
    app[STATE].clients["piarflow"] = pf
    async with TestClient(TestServer(app)) as client:
        r = await client.post("/piarflow/sponsors", json={}, headers={"Authorization": f"Bearer {token}"})
        assert r.status == 403 and (await r.json())["reason"] == "not_approved"
    assert pf.calls == []


@pytest.mark.parametrize("provider,path,fake", [
    ("tgrass", "/tgrass/check", lambda: FakeTG(TGrassError("boom secret detail", 500))),
    ("piarflow", "/piarflow/sponsors", lambda: FakePF(PiarFlowError("boom secret detail", 500))),
])
async def test_proxy_provider_errors_are_clean_json(tmp_path, db, provider, path, fake):
    bot_id = add_bot(db)
    approve(db, bot_id)
    token = db.sponsor_proxy_token(bot_id)
    app = build_app(cfg_for(tmp_path), db)
    app[STATE].clients[provider] = fake()
    async with TestClient(TestServer(app)) as client:
        r = await client.post(path, json={}, headers={"Authorization": f"Bearer {token}"})
        assert r.status == 502
        data = await r.json()
    assert data == {"status": "error", "reason": "provider_error"}


async def test_proxy_unix_socket_end_to_end_and_session_reuse(tmp_path, db):
    from child.sponsor_proxy import SponsorProxy

    bot_id = add_bot(db)
    approve(db, bot_id)
    cfg = cfg_for(tmp_path)
    runner = await start_proxy(cfg, db)
    try:
        sock = tmp_path / "sponsor_tasks.sock"
        assert stat.S_IMODE(os.stat(sock).st_mode) == 0o600
        runner.app[STATE].clients.update({"tgrass": FakeTG(), "piarflow": FakePF()})
        proxy = SponsorProxy.from_cfg({"sponsor_proxy": str(sock),
                                       "sponsor_proxy_token": db.sponsor_proxy_token(bot_id)})
        status, data, err = await proxy.post("tgrass", "/offers", {"tg_user_id": 1})
        assert (status, err) == (200, None) and data["path"] == "/offers"
        session = proxy._session
        status, data, err = await proxy.post("piarflow", "/sponsors", {"user_id": 1})
        assert status == 200 and proxy._session is session  # reused
        status, data, err = await proxy.post("tgrass", "/new_bot", {})
        assert (status, data, err) == (403, None, "http")
        await proxy.close()
        assert session.closed
    finally:
        await stop_proxy(runner, cfg)
    assert not (tmp_path / "sponsor_tasks.sock").exists()
    assert SponsorProxy.from_cfg({"sponsor_proxy": "", "sponsor_proxy_token": "x"}) is None


async def test_child_proxy_reports_unreachable_socket(tmp_path):
    from child.sponsor_proxy import SponsorProxy

    proxy = SponsorProxy(str(tmp_path / "missing.sock"), "t")
    status, data, err = await proxy.post("tgrass", "/offers", {})
    assert (status, data, err) == (0, None, "proxy")
    await proxy.close()


# ---------- child config: no keys, enabled-provider flags ----------
@pytest.mark.parametrize("tg,pf,expected", [
    (True, False, ["tgrass"]), (False, True, ["piarflow"]), (True, True, ["tgrass", "piarflow"]),
])
def test_child_config_has_no_keys_and_provider_flags(tmp_path, db, tg, pf, expected):
    bot_id = add_bot(db)
    approve(db, bot_id, tgrass=tg, piarflow=pf)
    sup = Supervisor(db, cfg_for(tmp_path), cmd=SLEEPER, creator_username="creator_bot")
    cfg = json.loads((sup.write_files(bot_id) / "config.json").read_text())
    raw = json.dumps(cfg)
    assert "tgrass_key" not in cfg and "piarflow_key" not in cfg
    assert TG_KEY not in raw and PF_KEY not in raw
    assert cfg["sponsor_providers"] == expected
    assert cfg["sponsor_proxy"].endswith("sponsor_tasks.sock") and cfg["sponsor_proxy_token"]


def test_child_config_without_providers_has_no_proxy(tmp_path, db):
    bot_id = add_bot(db)
    sup = Supervisor(db, cfg_for(tmp_path), cmd=SLEEPER, creator_username="creator_bot")
    cfg = json.loads((sup.write_files(bot_id) / "config.json").read_text())
    assert "sponsor_proxy" not in cfg and "sponsor_providers" not in cfg


@pytest.mark.parametrize("providers,tg,pf", [
    (["tgrass"], True, False), (["piarflow"], False, True), (["tgrass", "piarflow"], True, True),
])
async def test_child_only_builds_enabled_gates(tmp_path, providers, tg, pf):
    from child.core import ChildApp
    from child.files import write_config

    write_config(tmp_path, {"token": "42:TEST", "template": "clicker", "owner_id": OWNER, "username": "kid_bot",
                            "vip": False, "creator_username": "creator_bot",
                            "sponsor_proxy": str(tmp_path / "s.sock"), "sponsor_proxy_token": "tok",
                            "sponsor_providers": providers})
    app = ChildApp(tmp_path)
    assert (app.tgrass is not None) is tg
    assert (app.piarflow is not None) is pf
    for gate in (app.tgrass, app.piarflow):
        if gate is not None:
            assert gate.api_key == "" and gate.proxy is not None
            await gate.close()


# ---------- shared PiarFlow webhook ----------
async def test_shared_piarflow_secret_route_and_legacy_fallback(svc, db, caplog):  # noqa: F811
    a = add_bot(svc.ctx.db, token="111:AA", username="a")
    svc.ctx.db.conn.execute(
        "INSERT INTO pf_bots(bot_id,applicant_id,status,mode,api_key,pf_bot_id,users_at_apply,applied_at) "
        "VALUES(?,?, 'approved','factory','k',111,0,0)", (a, OWNER))
    db2 = svc.ctx.db
    credit_pf(db2, a, link=LINK, reward=40)
    seed_child(svc, a, "piarflow", link=LINK)
    shared = svc.shared_piarflow_url()
    assert "/webhooks/piarflow/all/" in shared
    path = shared.removeprefix("https://bnbb.tech")
    payload = {"tg_user_id": USER, "offer_link": LINK, "status": "unsubscribed", "bot_id": 111}
    async with TestClient(TestServer(svc.app())) as client:
        r = await client.post("/webhooks/piarflow/all/wrong-secret", data=json.dumps(payload))
        assert r.status == 404
        assert db2.scalar("SELECT COUNT(*) FROM unsubscribe_penalties") == 0
        with caplog.at_level("WARNING"):
            r = await client.post("/webhooks/piarflow", data=json.dumps(payload))
        assert r.status == 200
        assert any("deprecated PiarFlow webhook" in m for m in caplog.messages)
        assert db2.scalar("SELECT COUNT(*) FROM unsubscribe_penalties") == 1
        r = await client.post(path, data=json.dumps(payload))  # idempotent on the new route
        assert r.status == 200
        r = await client.post("/webhooks/piarflow/", data=json.dumps({"test": True}))
        assert r.status == 200
        r = await client.post("/webhooks/piarflow", data="not json")
        assert r.status == 400
    assert db2.scalar("SELECT COUNT(*) FROM unsubscribe_penalties") == 1


async def test_new_shared_piarflow_route_applies_penalty(svc):  # noqa: F811
    db2 = svc.ctx.db
    a = add_bot(db2, token="111:AA", username="a")
    db2.conn.execute(
        "INSERT INTO pf_bots(bot_id,applicant_id,status,mode,api_key,pf_bot_id,users_at_apply,applied_at) "
        "VALUES(?,?, 'approved','factory','k',111,0,0)", (a, OWNER))
    credit_pf(db2, a, link=LINK, reward=40)
    seed_child(svc, a, "piarflow", link=LINK)
    path = svc.shared_piarflow_url().removeprefix("https://bnbb.tech")
    payload = {"tg_user_id": USER, "offer_link": LINK, "status": "unsubscribed", "bot_id": 111}
    async with TestClient(TestServer(svc.app())) as client:
        r = await client.post(path, data=json.dumps(payload))
        assert r.status == 200
    assert db2.scalar("SELECT amount FROM transactions WHERE kind='piarflow_penalty'") == -40


# ---------- payout error texts ----------
def test_payout_error_text_mapping_and_escaping():
    from creator.child_payouts import IMMEDIATE_FAIL, PAYOUT_ERROR_TEXT, RETRYABLE, payout_error_text

    assert set(RETRYABLE) | set(IMMEDIATE_FAIL) <= set(PAYOUT_ERROR_TEXT)
    assert payout_error_text("insufficient_funds") == "на магазине LavePay не хватает USDT"
    assert payout_error_text("validation_error: нет адреса") == "неверные данные выплаты"
    assert payout_error_text(None) == "выплата не прошла"
    assert payout_error_text("") == "выплата не прошла"
    assert payout_error_text("<b>x</b> & y") == "&lt;b&gt;x&lt;/b&gt; &amp; y"
    assert len(payout_error_text("z" * 500)) == 120


# ---------- small fixes ----------
def test_verify_signature_rejects_bad_timestamps():
    from creator.lavepay import sign, verify_signature

    body = b"{}"
    ts = str(int(time.time()))
    assert verify_signature("s", ts, body, sign("s", ts, body))
    assert not verify_signature("s", "1" * 21, body, "v1=x")
    assert not verify_signature("s", "\u00b2", body, "v1=x")  # isdigit() but not int()
    assert not verify_signature("s", "", body, "v1=x")
    assert not verify_signature("s", ts, body, "")


class _FloodBot:
    def __init__(self, fails):
        self.fails, self.calls = fails, 0

    async def send_message(self, chat_id, text, **kw):
        self.calls += 1
        if self.calls <= self.fails:
            raise TelegramRetryAfter(SendMessage(chat_id=chat_id, text=text), "flood", 0)
        return True


async def test_safe_send_retries_at_most_three_times(monkeypatch):
    from child import core

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(core.asyncio, "sleep", fake_sleep)
    bot = _FloodBot(fails=1)
    assert await core.safe_send(bot, 1, "x") is True and bot.calls == 2
    bot = _FloodBot(fails=10)
    assert await core.safe_send(bot, 1, "x") is False and bot.calls == 3
    assert len(sleeps) == 3


async def test_child_admin_broadcast_accepts_media(tmp_path, bot, session):
    from tests.test_child_bots import OWNER as CHILD_OWNER
    from tests.test_child_bots import make

    app, feed = make(tmp_path, "clicker", bot)
    await feed(msg_update(CHILD_OWNER, "/start"))
    await feed(cb_update(CHILD_OWNER, "adm:bc"))
    session.clear()
    photo = [{"file_id": "p1", "file_unique_id": "u1", "width": 10, "height": 10}]
    await feed(msg_update(CHILD_OWNER, None, photo=photo, caption="Фото для всех"))
    assert any("Предпросмотр" in t for t in session.texts())
    await feed(cb_update(CHILD_OWNER, "adm:bcgo"))
    for _ in range(50):
        if session.of(CopyMessage):
            break
        await asyncio.sleep(0.05)
    assert session.of(CopyMessage)
