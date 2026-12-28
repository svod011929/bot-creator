import pytest
from aiogram.methods import AnswerPreCheckoutQuery, SendInvoice
from aiogram.types import Update

from child import rsplus as rp
from child.core import ChildApp
from child.inline_nav import menu_callback
from child.refstars import click_ready
from tests.conftest import cb_update, msg_update, user
from tests.test_refstars_79 import OWNER, A, B, setup


async def test_boost(tmp_path, bot, session):
    app, feed = await setup(tmp_path, bot)
    app.set("boost_price", 599)
    app.set("star_click_reward", 0.1)
    await feed(cb_update(A, menu_callback(rp.BOOST)))
    await feed(cb_update(A, "rp:pay"))
    invoice = session.of(SendInvoice)[-1]
    assert invoice.currency == "XTR" and invoice.prices[0].amount == 599
    pay = dict(currency="XTR", total_amount=599, invoice_payload=invoice.payload)
    for uid, amount, ok in [(B, 599, False), (A, 600, False), (A, 599, True)]:
        q = {**pay, "id": "test", "from": user(uid), "total_amount": amount}
        await feed(Update.model_validate({"update_id": 900 + amount + uid, "pre_checkout_query": q}))
        assert session.of(AnswerPreCheckoutQuery)[-1].ok == ok
    payment = dict(**pay, telegram_payment_charge_id="charge", provider_payment_charge_id="")
    await feed(msg_update(A, successful_payment=payment))
    end = rp.until(app.db, A)
    assert 15 * 86400 - 5 <= end - rp.now() <= 15 * 86400
    await feed(msg_update(A, successful_payment=payment))
    assert rp.until(app.db, A) == end
    await feed(msg_update(222, f"/start r{A}"))
    assert app.db.user(A)["balance"] == 200 and click_ready(app, A) == 25
    await feed(msg_update(A, refunded_payment=payment))
    assert not rp.boosted(app.db, A)


async def test_utm(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    await feed(cb_update(OWNER, "rp:add"))
    await feed(msg_update(OWNER, "ad_1"))
    await feed(cb_update(OWNER, "rp:tag:ad_1:0"))
    for uid in (A, A, 500, 500):
        await feed(msg_update(uid, "/start utm_ad_1"))
    assert tuple(app.db.one("SELECT count(*),sum(fresh) FROM rp_sources")) == (2, 1)
    await feed(cb_update(OWNER, "rp:toggle:ad_1:0"))
    await feed(msg_update(B, "/start utm_ad_1"))
    assert app.db.scalar("SELECT COUNT(*) FROM rp_sources") == 2


async def test_lottery(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    db = app.db
    db.add_balance(A, 1000)
    await feed(cb_update(A, "rp:new"))
    assert not db.scalar("SELECT COUNT(*) FROM rp_draw")
    await feed(cb_update(OWNER, "rp:new"))
    await feed(msg_update(OWNER, "5"))
    await feed(cb_update(A, "rp:ticket:1"))
    token = db.scalar("SELECT token FROM rs_action WHERE kind='ticket'")
    assert token
    for _ in range(2):
        await feed(cb_update(A, f"rp:buy:{token}"))
    assert db.user(A)["balance"] == 500
    await feed(cb_update(B, "rp:end:1"))
    assert db.user(A)["balance"] == 500
    for _ in range(2):
        await feed(cb_update(OWNER, "rp:end:1"))
    assert db.user(A)["balance"] == 800


async def test_duel(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    app.set("duel_limit", 5)
    for uid in (A, B):
        app.db.add_balance(uid, 500)
    await feed(cb_update(A, menu_callback(rp.GAMES)))
    await feed(cb_update(A, "rp:duel"))
    await feed(msg_update(A, f"{B} 5"))
    key = app.db.scalar("SELECT id FROM rp_matches")
    assert key
    with pytest.raises(ValueError):
        rp.move(app, B, key, 1)
    await feed(cb_update(A, f"rp:move:{key}:0"))
    assert app.db.user(A)["balance"] == 500
    for _ in range(2):
        await feed(cb_update(B, f"rp:move:{key}:1"))
    assert app.db.user(A)["balance"] == 0 and app.db.user(B)["balance"] == 1000


async def test_upgrade(tmp_path, bot):
    app, feed = await setup(tmp_path, bot)
    app.db.exec("CREATE TABLE star_cards(legacy TEXT)")
    app.db.exec("INSERT INTO star_cards VALUES('keep')")
    child = ChildApp(tmp_path)
    assert not child.sky and not child.tracks
    assert child.db.scalar("SELECT legacy FROM star_cards") == "keep"
    assert not any(k.startswith("sky_") for k in child.s)
    assert "Созвездия" not in str(child.menu(A))
