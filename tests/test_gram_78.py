import pytest

from child import gram_game as game
from child.core import ChildApp
from child.payout_flow import build_job
from creator.digishop_invoices import DigishopInvoiceService
from creator.gram_pay import settle
from creator.owner_payouts import child_flags
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import OWNER, A, B, make
from tests.test_child_lavepay_payouts import TRC20, FakeOwnerLave, _bot_dir, _connect, _ctx


@pytest.mark.parametrize("key", game.GAMES)
async def test_round(tmp_path, bot, key):
    app, feed = make(tmp_path, "gram", bot)
    await feed(msg_update(A, "/start"))
    await feed(cb_update(A, f"gr:bet:{A}:{key}:0:10"))
    token = app.db.scalar("SELECT token FROM gram_rounds")
    assert token
    with pytest.raises(ValueError):
        game.move(app, B, A, token, "start")
    await feed(cb_update(A, f"gr:move:{token}:start"))
    with pytest.raises(ValueError):
        game.move(app, A, A, token, "start")
    assert app.db.user(A)["balance"] == 0
    with pytest.raises(ValueError):
        game.offer(app, A, A, key, 10, True)


async def test_group(tmp_path, bot):
    app, feed = make(tmp_path, "gram", bot)
    for uid in (A, B):
        await feed(msg_update(uid, "/start"))
    chat = dict(id=-100, type="group")
    await feed(msg_update(A, "/duel 10", chat=chat))
    token = app.db.scalar("SELECT token FROM gram_duels")
    assert token
    await feed(cb_update(B, f"gr:duel:{token}", chat=chat))
    assert app.db.scalar("SELECT COUNT(*) FROM gram_log") == 2
    assert app.db.scalar("SELECT SUM(demo) FROM gram_players") == 200000
    with pytest.raises(ValueError):
        game.duel(app.db, -100, B, token)


async def test_payment(tmp_path):
    ctx, payouts, _ = _ctx(tmp_path, gram_access=f"7:{OWNER}:99:{A}")
    path = _bot_dir(tmp_path, ctx.db, "gram")
    await _connect(ctx, FakeOwnerLave())
    assert child_flags(ctx.cfg, ctx.db, 7)["gram_live"]
    app = ChildApp(path)
    db = app.db
    db.upsert_user(A, None, "a", None)
    db.exec("INSERT INTO gram_deposits(ref,uid,owner,merchant,cents,ts) VALUES('abc',?,?,99,100,1)", A, OWNER)

    class Invoice:
        async def request(self, method, path, body):
            assert body["amount"] == "1.00"
            self.inv = dict(body, merchant_id=99, id="inv", pay_url="https://laveshka.io/pay/abc")
            return self.inv

        async def get_invoice(self, ref):
            return dict(self.inv, status="paid")

        async def close(self):
            pass

    client = Invoice()

    async def factory(bid):
        return client

    service = DigishopInvoiceService(ctx, factory)
    await service.poll_once()
    row = db.one("SELECT * FROM gram_deposits")
    assert row["status"] == "pending"
    paid = await client.get_invoice("inv")
    for bad in [dict(amount="2"), dict(currency="USD"), dict(merchant_id=98), dict(order_id="bad"), dict(id="x")]:
        assert not settle(db, row, {**paid, **bad}, 7)
    await service.poll_once()
    assert not settle(db, row, paid, 7)
    assert db.user(A)["balance"] == 10000
    job = build_job(app, {"address": TRC20}, 10000)
    assert job["amount_asset"] == "1"
    wid = db.create_withdrawal(A, 10000, "USDT", currency="GRAM", method="usdt_trc20", payout=job)
    assert payouts.job_amounts(7, wid) == ("1", None)


async def test_wallet_flow(tmp_path, bot):
    from child.files import read_config, write_config
    from child.inline_nav import menu_callback
    from child.templates.gram import BANK, BONUS, PLAY, TOP

    app, feed = make(tmp_path, "gram", bot)
    await feed(msg_update(A, "/start"))
    for label in (BANK, BONUS, BONUS, PLAY, TOP):
        await feed(cb_update(A, menu_callback(label)))
    assert game.player(app.db, A)["demo"] == 350000
    cfg = dict(read_config(tmp_path), bot_id=7, gram_live=True, gram_members=[A], gram_merchant=99,
               lavepay_payouts_enabled=True, lavepay_unit_kind="usdt", lavepay_unit_rate="0.01")
    write_config(tmp_path, cfg)
    for _ in range(2):
        await feed(cb_update(A, "gr:deposit:100"))
    assert app.db.scalar("SELECT COUNT(*) FROM gram_deposits") == 1
    app.db.add_balance(A, 10000)
    await feed(cb_update(A, menu_callback("💸 Вывод")))
    await feed(msg_update(A, "100"))
    await feed(msg_update(A, TRC20))
    assert app.db.user(A)["balance"] == 0
    assert app.db.payout_job(1)["amount_asset"] == "1"
    app.db.add_balance(A, 10000)
    with pytest.raises(ValueError):
        game.offer(app, A, -100, "coin", 10, True)
    token, _ = game.offer(app, A, A, "coin", 10, True)
    token, _ = game.move(app, A, A, token, "start")
    assert app.db.user(A)["balance"] == 9000
    game.move(app, A, A, token, "heads")
    assert app.db.user(A)["balance"] in (9000, 10900)
    assert game.player(app.db, A)["demo"] == 350000
