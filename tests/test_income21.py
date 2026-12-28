import pytest

from child import ads as a
from creator import ad_network as net
from creator import income_center as ic
from creator.miniapp_views import _admin_networks, _earnings
from tests.conftest import cb_update
from tests.test_creator_flow import BUYER, OWNER, REFERRER
from tests.test_creator_flow import env as previous_env
from tests.test_network20 import launch, prepare

env = previous_env


async def pending(env):
    x, bid = await prepare(env)
    cid = launch(x)
    net.activate(x.db, BUYER, net.distribute(x.db, bid, BUYER)[0]["ticket"])
    return x, bid, a.report(x, BUYER, cid, "proof")


async def test_payment(env):
    ctx, feed, session = env
    x, bid, sid = await pending(env)
    db = ctx.db
    r, c = ic.snapshot(db, REFERRER, "7")
    assert r.net == 0 and c["pending"] == 1 and c["amount"] == "2 ₽" and c["ready"] == 1
    a.decide(x, OWNER, sid, True)
    result = _earnings(db, REFERRER, {"period": "7"})
    c = result["center"]
    assert c["pending"] == 0 and c["top"][0]["id"] == str(bid)
    assert sum(p["net_kop"] for p in c["points"]) == 200 and result["net"] == "2 ₽"
    assert _admin_networks(db, {"period": "7"})["network"] == dict(
        count=1, workers="7,50 ₽", publishers="2 ₽", fees="0,50 ₽", total="10 ₽", sites=1
    )
    await feed(cb_update(REFERRER, f"mon:bot:{bid}:7"))
    assert "Сеть Креатора: 2 ₽" in session.texts()[-1]
    db.transfer_bot(bid, BUYER)
    assert ic.snapshot(db, BUYER, "all", bid)[0].net == 0
    with pytest.raises(LookupError):
        ic.snapshot(db, REFERRER, "7", bid)
    r, c = ic.snapshot(db, REFERRER, "all")
    assert r.net == 200 and not c["top"] and not c["trend"]


async def test_period(env):
    x, bid, sid = await pending(env)
    a.decide(x, OWNER, sid, True)
    db = x.db.raw
    t = db.scalar("SELECT paid FROM net_sources WHERE report=?", sid)
    assert ic.snapshot(db, REFERRER, "7", bid, t - 1)[0].net == 0
    assert ic.snapshot(db, REFERRER, "7", bid, t + 7 * 86400)[0].net == 200
    r, c = ic.snapshot(db, REFERRER, "7", bid, t + 7 * 86400 + 1)
    assert r.net == 0 and "-100.0%" in c["trend"]


async def test_denial(env):
    x, bid, sid = await pending(env)
    a.decide(x, OWNER, sid, False, "invalid")
    r, c = ic.snapshot(x.db.raw, REFERRER, "30", bid)
    assert not c["pending"] and not r.net
