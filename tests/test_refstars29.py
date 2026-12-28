"""Offline payment tests. No production tokens, Telegram sessions, sends, or HTTP purchases."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from child import rs29 as pay
from child import rs29_ui as ui
from child.__main__ import build_dispatcher
from child.core import ChildApp
from creator import rs29 as service
from creator import rs29_mt as mt
from creator import rs29_worker as worker
from creator.keyboards import bot_card_kb
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import env  # noqa: F401
from tests.test_refstars_79 import OWNER, A, B

CATALOG = [("10001", 15, "🧸", 13)]
CHAN = -10011223564


@pytest.fixture
async def project(env, bot):  # noqa: F811
    ctx, feed, session = env
    db = ctx.db
    db.upsert_user(OWNER, "u1", "Test", None)
    bid = db.materialize_draft(db.create_draft(OWNER, "starbot", "42:TEST", "kid_bot", "Test"), 10)
    db.conn.execute("UPDATE bots SET status='running',desired=1 WHERE id=?", (bid,))
    app = ChildApp(ctx.sup.write_files(bid))
    dp = build_dispatcher(app)

    async def kid(update):
        await dp.feed_update(bot, update)

    for uid in (OWNER, A, B):
        await kid(msg_update(uid, "/start"))
    app.db.add_balance(A, 50000)

    def row():
        return service.account(db, bid, OWNER, True)

    def change(**kw):
        service.change(ctx.cfg, db, bid, OWNER, row()["revision"], **kw)

    def enable():
        change(mt_secret=b"test-only")
        pay.cache(app.db, CATALOG)
        change(gifts=1)

    def reserve():
        return pay.reserve(app, NS(id=A, username="u10"), pay.GIFT, 15, "10001", row()["epoch"], 13)

    p = NS(
        ctx=ctx,
        bid=bid,
        app=app,
        d=app.db,
        kid=kid,
        feed=feed,
        session=session,
        row=row,
        change=change,
        enable=enable,
        reserve=reserve,
    )
    yield p
    app.db.conn.close()


def buttons(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


async def test_ui_owner_access_and_replay(project):
    p = project
    assert not pay.available(p.app)
    from creator.bot_setup import view
    assert f"b:{p.bid}:set" in buttons(bot_card_kb(p.ctx.db.bot(p.bid), False))
    assert f"c29:{p.bid}:home" in buttons(view(p.ctx, p.ctx.db.bot(p.bid), "settings")[1])
    await p.feed(cb_update(B, f"c29:{p.bid}:home"))
    assert not p.ctx.db.scalar("SELECT count(*) FROM rs29_accounts")
    await p.feed(msg_update(OWNER, f"/start rs29_{p.bid}"))
    assert p.ctx.db.scalar("SELECT count(*) FROM rs29_accounts") == 1
    await p.kid(cb_update(OWNER, "r9:admin"))
    p.enable()
    assert "r9:menu" in buttons(p.app.classic_menu(A))
    for route in ["r9:menu", "r9:gifts:0", "r9:gift:10001:15"]:
        await p.kid(cb_update(A, route))
    key = p.d.scalar("SELECT token FROM rs_action WHERE kind='rs29'")
    assert key
    for uid in [B, A, A]:
        await p.kid(cb_update(uid, "r9:pay:" + key))
    assert p.d.user(A)["balance"] == 48500
    assert p.d.scalar("SELECT COUNT(*) FROM withdrawals") == 1
    assert p.d.payout_job(1)["status"] == "queued"
    for uid in [A, OWNER]:
        await p.kid(cb_update(uid, "wd:no:1:0"))
        await p.kid(cb_update(uid, "wh:detail:mine:0:1"))
    await p.kid(cb_update(OWNER, "wh:detail:pending:0:1"))
    assert p.d.user(A)["balance"] == 48500
    p.change(gifts=0)
    assert p.d.payout_job(1)["status"] == "awaiting_approval"
    await p.kid(cb_update(OWNER, "r9:ask:cancel:1"))
    key = p.d.scalar("SELECT token FROM rs_action WHERE kind='audit29'")
    assert key
    for uid in [B, OWNER, OWNER]:
        await p.kid(cb_update(uid, "r9:resolve:" + key))
    assert p.d.user(A)["balance"] == 50000
    assert p.d.payout_job(1)["status"] == "cancelled"


class Personal:
    def __init__(self):
        self.transfers = []
        self.balance = 150
        self.price = 15
        self.to = A
        self.owner = OWNER
        self.lost = False
        self.revoked = False
        self.session = NS(save=lambda: "test-session-only")

    async def get_me(self):
        return NS(bot=False, id=self.owner)

    async def get_entity(self, name):
        assert name == "@u10"
        return mt.libraries()[0].types.User(id=self.to, access_hash=3)

    async def get_input_entity(self, entity):
        return mt.libraries()[0].types.InputPeerUser(entity.id, 3)

    async def __call__(self, req):
        tg = mt.libraries()[0]
        fun, t = tg.functions.payments, tg.types
        if isinstance(req, fun.GetStarsStatusRequest):
            assert isinstance(req.peer, t.InputPeerSelf)
            return NS(balance=NS(amount=self.balance))
        if isinstance(req, fun.GetStarGiftsRequest):
            return NS(
                gifts=[
                    t.StarGift(id=10001, sticker=None, stars=15, convert_stars=13),
                    t.StarGift(id=10002, sticker=None, stars=25, convert_stars=20, sold_out=True),
                ]
            )
        if isinstance(req, fun.GetPaymentFormRequest):
            return t.payments.PaymentFormStarGift(452 + len(self.transfers), NS(currency="XTR", prices=[NS(amount=self.price)]))
        assert isinstance(req, fun.SendStarsFormRequest)
        invoice = req.invoice
        assert not invoice.hide_name and invoice.gift_id == 10001 and invoice.peer.user_id == A
        self.transfers.append(req)
        if self.lost:
            raise TimeoutError
        return t.payments.PaymentResult(t.UpdatesTooLong())

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def log_out(self):
        self.revoked = True
        return True

    async def qr_login(self):
        return NS(wait=self.get_me, url="tg://login?token=test-only", expires=datetime.now(timezone.utc))


@pytest.fixture
def accounts(monkeypatch):
    sender = Personal()
    monkeypatch.setattr(mt, "existing", lambda *a: sender)
    chatbot = NS(
        get_chat=AsyncMock(return_value=NS(id=A, type="private", username="u10")),
        send_message=AsyncMock(return_value=NS(message_id=321)),
    )
    return sender, chatbot


async def test_owner_gift_report_and_restart(project, accounts, monkeypatch):
    p = project
    sender, bot = accounts
    p.enable()
    p.change(channel=CHAN)
    assert await mt.refresh(p.ctx.cfg, p.ctx.db, p.row()) == (150, 1)
    wid = p.reserve()
    await asyncio.gather(*(worker.process(p.ctx, p.row(), p.d, bot) for _ in range(2)))
    await worker.process(p.ctx, p.row(), p.d, bot)
    assert len(sender.transfers) == 1 and p.d.withdrawal(wid)["status"] == "paid"
    assert p.d.payout_job(wid)["provider_id"] == "tg-form:452"
    assert p.d.user(A)["balance"] == 48500
    monkeypatch.setattr(service, "channel", AsyncMock(return_value=CHAN))
    for _ in range(2):
        await worker.report(p.ctx, p.row(), p.d, bot)
    posts = [c.args[1] for c in bot.send_message.await_args_list if c.args[0] == CHAN]
    assert len(posts) == 1 and "u10" not in posts[0] and "15 ⭐" in posts[0]
    assert p.d.scalar("SELECT message_id FROM rs29_posts") == 321
    assert "Ответ сервиса" in ui.journal(p.d, 0)[0]


@pytest.mark.parametrize("attr,value", [("price", 20), ("to", B), ("balance", 0), ("owner", B)])
async def test_preflight_holds(project, accounts, attr, value):
    p = project
    sender, bot = accounts
    setattr(sender, attr, value)
    p.enable()
    wid = p.reserve()
    await worker.process(p.ctx, p.row(), p.d, bot)
    assert not sender.transfers and p.d.payout_job(wid)["status"] == "awaiting_approval"
    with pytest.raises(ValueError):
        pay.decide(p.app, A, wid, "cancel")
    pay.decide(p.app, OWNER, wid, "cancel")
    with pytest.raises(ValueError):
        pay.decide(p.app, OWNER, wid, "cancel")
    assert p.d.user(A)["balance"] == 50000


async def test_unknown_stays_submitted(project, accounts):
    p = project
    sender, bot = accounts
    sender.lost = True
    p.enable()
    wid = p.reserve()
    for _ in range(2):
        with service.child(p.ctx.cfg, p.ctx.db, p.bid, OWNER) as d:
            await worker.process(p.ctx, p.row(), d, bot)
    assert len(sender.transfers) == 1 and p.d.payout_job(wid)["error"] == "uncertain"
    assert not p.d.cancel_payout_and_reject(wid)
    with pytest.raises(ValueError):
        pay.decide(p.app, OWNER, wid, "unsent")
    p.d.exec("UPDATE payout_jobs SET submitted_at=0")
    pay.decide(p.app, OWNER, wid, "unsent")
    with pytest.raises(ValueError):
        pay.decide(p.app, OWNER, wid, "sent")
    assert p.d.user(A)["balance"] == 50000 and p.d.withdrawal(wid)["status"] == "failed"


async def test_no_daily_limit_stars_and_old_orders(project, accounts, monkeypatch):
    p = project
    old = p.d.create_withdrawal(B, 1500, "test", currency="⭐")
    assert not old
    p.d.add_balance(B, 1500)
    old = p.d.create_withdrawal(B, 1500, "manual", currency="⭐")
    p.change(credential=b"test-only")
    p.change(stars=1, channel=CHAN)
    p.d.resolve_withdrawal(old, True)
    assert not p.d.scalar("SELECT count(*) FROM rs29_posts")
    p.d.add_balance(A, 60000000)
    _, bot = accounts
    frag = NS(
        balance=AsyncMock(return_value=8000),
        recipient=AsyncMock(return_value=True),
        buy=AsyncMock(side_effect=[("first", "1600", "hash1"), ("second", "1600", "hash2")]),
    )
    monkeypatch.setattr(service, "client", lambda *a: frag)
    for _ in range(2):
        wid = pay.reserve(p.app, NS(id=A, username="u10"), pay.STARS, 150000, "u10", p.row()["epoch"])
        await worker.process(p.ctx, p.row(), p.d, bot)
        assert p.d.withdrawal(wid)["status"] == "paid"
    assert frag.buy.await_count == 2
    assert p.d.user(A)["balance"] == 30050000


@pytest.mark.parametrize("wrong", [False, True])
async def test_owner_qr_only(project, monkeypatch, wrong):
    p = project
    p.row()
    fake = Personal()
    if wrong:
        fake.owner = B
    monkeypatch.setattr(mt, "make_client", lambda *a: fake)
    logins = mt.Logins()
    ticket = service.issue(p.ctx.db, p.bid, OWNER)
    packet = {"bot_id": p.bid, "ticket": ticket, "action": "qr", "api_id": 42, "api_hash": "a" * 32, "consent": True}

    async def submit(uid, body):
        return await logins.handle(p.ctx.cfg, p.ctx.db, uid, body, lambda: uid)

    with pytest.raises(ValueError):
        await submit(B, packet)
    with pytest.raises(ValueError):
        await submit(OWNER, dict(packet, action="otp"))
    result = await submit(OWNER, packet)
    assert result["matrix"] and "test-only" not in json.dumps(result)
    await asyncio.gather(*(v[1] for v in logins.pending.values()))
    status = await submit(OWNER, dict(packet, action="status"))
    assert status["ok"] == (not wrong)
    assert fake.revoked == wrong and not p.row()["gifts"]
    if wrong:
        assert not p.row()["mt_secret"]
    else:
        assert b"test-session-only" not in p.row()["mt_secret"]
        assert not any("session" in k for k in p.app.cfg)
        p.ctx.db.conn.execute("UPDATE bots SET owner_id=? WHERE id=?", (B, p.bid))
        assert not p.ctx.db.scalar("SELECT count(*) FROM rs29_accounts")
    await logins.close()


def last_action(p):
    for m in reversed(p.session.requests):
        if getattr(m, "reply_markup", None):
            for row in m.reply_markup.inline_keyboard:
                for b in row:
                    if ":yes:" in (b.callback_data or ""):
                        return b.callback_data
    raise AssertionError("no confirmation")


async def test_real_navigation_and_pause(project, accounts, monkeypatch):
    from creator import rs29_admin as admin

    p = project
    p.change(mt_secret=b"test-only")
    prefix = f"c29:{p.bid}:"
    await p.feed(cb_update(OWNER, prefix + "gifts"))
    action = last_action(p)
    assert not p.row()["gifts"]
    await p.feed(cb_update(OWNER, action))
    assert p.row()["gifts"] and pay.available(p.app)
    await p.feed(cb_update(OWNER, prefix + "gifts"))
    await p.feed(cb_update(OWNER, action))
    assert not pay.available(p.app)

    def bot(token):
        return NS(
            id=42,
            session=NS(close=AsyncMock()),
            get_chat=AsyncMock(return_value=NS(id=CHAN, type="channel")),
            get_chat_member=AsyncMock(return_value=NS(status="administrator", can_post_messages=True)),
        )

    monkeypatch.setattr(admin, "Bot", bot)
    await p.feed(cb_update(OWNER, prefix + "channel"))
    await p.feed(msg_update(OWNER, "@channel"))
    assert not p.row()["channel"]
    await p.feed(cb_update(OWNER, last_action(p)))
    assert p.row()["channel"] == CHAN
    await p.feed(cb_update(OWNER, prefix + "logout"))
    await p.feed(cb_update(OWNER, last_action(p)))
    assert not p.row()["mt_secret"] and accounts[0].revoked


async def test_miniapp_http_permissions(project, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from creator.miniapp import make_app
    from tests.test_miniapp import ORIGIN, TOKEN, signed

    p = project
    ctx = p.ctx
    ctx.cfg.miniapp_url = ORIGIN + "/miniapp/"
    ctx.cfg.miniapp_port = 8098
    ctx.cfg.bot_token = TOKEN
    ctx.miniapp_ready = True
    await p.feed(cb_update(OWNER, f"c29:{p.bid}:mt"))
    ticket = p.row()["ticket"]
    assert ticket and ticket.startswith("M")
    fake = Personal()
    monkeypatch.setattr(mt, "make_client", lambda *a: fake)
    app = make_app(ctx.db, ctx.cfg, AsyncMock(return_value=True))
    async with TestClient(TestServer(app)) as client:
        for ext in ["html", "js", "css"]:
            res = await client.get("/miniapp/rs29." + ext)
            assert res.status == 200 and "no-store" in res.headers["Cache-Control"]
            assert "telegram" in (await res.text()).lower() or ext == "css"
        data = dict(bot_id=p.bid, ticket=ticket, action="qr", api_id=42, api_hash="b" * 32, consent=True, init_data=signed(OWNER))

        async def send(body, origin=ORIGIN):
            return await client.post("/miniapp/rs29", json=body, headers={"Origin": origin})

        assert (await send(data, "https://wrong.test")).status == 403
        assert (await send(dict(data, init_data="bad"))).status == 401
        assert (await send(dict(data, action="stars"))).status == 400
        assert (await send(dict(data, consent=False))).status == 400
        assert (await send(dict(data, init_data=signed(B)))).status == 403
        res = await send(data)
        assert res.status == 200 and "matrix" in await res.json()
        for _ in range(10):
            res = await send(dict(data, action="status"))
            result = await res.json()
            if not result.get("waiting"):
                break
        assert result["ok"] and not p.row()["gifts"]
        assert (await send(data)).status == 400
        assert (await send(dict(data, action="status"))).status == 400


async def test_two_factor_stop(project, monkeypatch):
    p = project
    p.row()
    fake = Personal()
    error = mt.libraries()[0].errors.SessionPasswordNeededError(request=None)
    fake.get_me = AsyncMock(side_effect=error)
    monkeypatch.setattr(mt, "make_client", lambda *a: fake)
    attempts = mt.Logins()
    ticket = service.issue(p.ctx.db, p.bid, OWNER)
    packet = dict(bot_id=p.bid, ticket=ticket, action="qr", api_id=42, api_hash="b" * 32, consent=True)

    async def call(action):
        return await attempts.handle(p.ctx.cfg, p.ctx.db, OWNER, dict(packet, action=action), lambda: OWNER)

    assert (await call("qr"))["waiting"]
    await asyncio.gather(*(t for _, t in attempts.pending.values()))
    status = await call("status")
    assert not status["ok"] and "2FA" in status["message"]
    assert not p.row()["mt_secret"] and fake.revoked
    await attempts.close()


async def test_report_and_timeout_are_independent(project, accounts, monkeypatch):
    p = project
    sender, bot = accounts
    p.enable()
    p.change(channel=CHAN)
    wid = p.reserve()
    await worker.process(p.ctx, p.row(), p.d, bot)
    monkeypatch.setattr(service, "channel", AsyncMock(return_value=CHAN))
    bot.send_message = AsyncMock(side_effect=TimeoutError)
    for _ in range(2):
        await worker.report(p.ctx, p.row(), p.d, bot)
    assert p.d.scalar("SELECT state FROM rs29_posts") == "uncertain"
    assert len([c for c in bot.send_message.await_args_list if c.args[0] == CHAN]) == 1
    assert len(sender.transfers) == 1 and p.d.withdrawal(wid)["status"] == "paid"
    assert p.d.user(A)["balance"] == 48500


async def test_transfer_between_preflight_and_send(project, accounts, monkeypatch):
    p = project
    p.enable()
    wid = p.reserve()
    sender, bot = accounts
    orig = mt.prepare

    async def switch(*a):
        req = await orig(*a)
        p.ctx.db.conn.execute("UPDATE bots SET owner_id=? WHERE id=?", (B, p.bid))
        return req

    monkeypatch.setattr(mt, "prepare", switch)
    with pytest.raises(ValueError):
        await worker.process(p.ctx, p.row(), p.d, bot)
    assert not sender.transfers and p.d.payout_job(wid)["status"] == "awaiting_approval"
    assert not p.ctx.db.scalar("SELECT count(*) FROM rs29_accounts")


async def test_stars_auth_and_balance(project, monkeypatch):
    p = project
    p.row()
    key = "example-only-private-token"
    ticket = service.issue(p.ctx.db, p.bid, OWNER, "frag")
    calls = AsyncMock(
        side_effect=[
            dict(balance="10.20", balanceCurrency="usdt"),
            dict(recipient="r"),
            dict(transactionId="tx1", messageHash="ref", amount="2.85"),
        ]
    )
    monkeypatch.setattr(service.Frag, "request", calls)
    auth = mt.Logins()
    response = await auth.handle(
        p.ctx.cfg, p.ctx.db, OWNER, dict(bot_id=p.bid, ticket=ticket, key=key, action="stars", consent=True), lambda: OWNER
    )
    assert response["ok"] and key not in str(response) and key.encode() not in p.row()["credential"]
    assert not p.row()["stars"]
    api = service.client(p.ctx.cfg, p.row())
    assert await api.recipient("u10", 50)
    assert await api.buy("u10", 50) == ("tx1", "2.85", "ref")
    assert calls.await_args.args == ("POST", "/stars/buy")
    assert key not in ui.journal(p.d, 0)[0]


async def test_resume_only_before_submission(project, accounts, monkeypatch):
    p = project
    p.enable()
    sender, bot = accounts
    sender.balance = 0
    bot.session = NS(close=AsyncMock())
    monkeypatch.setattr(worker, "Bot", lambda token: bot)
    wid = p.reserve()
    await worker.tick(p.ctx, p.bid)
    assert not sender.transfers and pay.resumable(p.d.payout_job(wid))
    sender.balance = 100
    await p.kid(cb_update(OWNER, f"r9:ask:resume:{wid}"))
    token = p.d.scalar("SELECT token FROM rs_action WHERE kind='audit29'")
    assert token
    await p.kid(cb_update(OWNER, "r9:resolve:" + token))
    await worker.tick(p.ctx, p.bid)
    assert p.d.withdrawal(wid)["status"] == "paid" and len(sender.transfers) == 1
    assert p.d.user(A)["balance"] == 48500
    with pytest.raises(ValueError):
        pay.decide(p.app, OWNER, wid, "resume")
    assert not pay.resumable(p.d.payout_job(wid))


async def test_stars_input_and_declined_unknown(project, accounts, monkeypatch):
    p = project
    p.change(credential=b"test-only")
    p.change(stars=1)
    await p.kid(cb_update(A, "r9:stars"))
    await p.kid(msg_update(A, "49"))
    assert not p.d.scalar("SELECT token FROM rs_action WHERE kind='rs29'")
    await p.kid(msg_update(A, "100"))
    key = p.d.scalar("SELECT token FROM rs_action WHERE kind='rs29'")
    assert key
    await p.kid(cb_update(A, "r9:pay:" + key))
    _, bot = accounts
    frag = NS(
        balance=AsyncMock(return_value=100), recipient=AsyncMock(return_value=True), buy=AsyncMock(side_effect=TimeoutError)
    )
    monkeypatch.setattr(service, "client", lambda *a: frag)
    for _ in range(2):
        await worker.process(p.ctx, p.row(), p.d, bot)
    assert frag.buy.await_count == 1 and p.d.user(A)["balance"] == 40000
    assert not pay.resumable(p.d.payout_job(1))
    with pytest.raises(ValueError):
        pay.decide(p.app, OWNER, 1, "resume")
