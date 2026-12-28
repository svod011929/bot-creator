"""Finance Center: exact money, unknown values, access, pagination and no writes."""
from __future__ import annotations

import json
from contextlib import closing

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import miniapp, miniapp_views
from creator.config import Config
from creator.db import DB, now
from creator.finance_center import CASH_CATEGORIES, current_month, month_bounds, save_cash_entry, shift_month
from creator.finance_evidence import import_entries, parse_csv
from creator.staff_access import ALL, save_grant
from tests.test_miniapp import ADMIN, ORIGIN, TOKEN, UID, signed


@pytest.fixture
def setup(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as db:
        cfg = Config(bot_token=TOKEN, admin_ids={ADMIN}, miniapp_url=ORIGIN + miniapp.PATH, miniapp_port=8098)
        for uid in (ADMIN, UID, 99):
            db.upsert_user(uid, None, "fixture-private-name")
        yield db, cfg


def report(setup, section="overview", *, uid=ADMIN, **args):
    return miniapp_views.project(*setup, uid, {"view": "admin_finance", "section": section, **args})["data"]


def test_trend_unknown_partial_complete_and_exact(setup):
    db, _ = setup
    month = current_month()
    previous = shift_month(month, -1)
    save_cash_entry(db, month, "tgrass", 0, admin_id=ADMIN, expected_revision=0)
    save_cash_entry(db, month, "client", 12345, admin_id=ADMIN, expected_revision=0)
    for key in CASH_CATEGORIES:
        save_cash_entry(db, previous, key, {"client": 100, "operations": 201}.get(key, 0),
                        admin_id=ADMIN, expected_revision=0)
    before = db.conn.total_changes
    d = report(setup)
    assert d["net"] is None and d["missing"] == 8
    empty, complete, partial = d["trend"][-3:]
    assert empty["incoming"]["amount"] is None and empty["incoming"]["bar"] is None
    assert complete["net"] == "-1,01 ₽" and complete["outgoing"]["amount"] == "2,01 ₽"
    assert partial["incoming"] == {"amount": "123,45 ₽", "known": 2, "total": 6, "bar": 1000}
    assert partial["outgoing"]["amount"] is None and partial["net"] is None
    assert len(report(setup, month="2000-01")["trend"]) == 1
    assert db.conn.total_changes == before


def test_ledger_month_pagination_and_no_secrets(setup):
    db, _ = setup
    start, end = month_bounds(current_month())
    for i in range(14):
        db.conn.execute("INSERT INTO payments VALUES(?,?,?,?,?)",
                        (f"lave:fixture-private-{i}", UID, 101, "fixture-private-payload", start + i))
    db.conn.execute("INSERT INTO payments VALUES('fixture-private-stars',?,?,?,?)", (UID, 5, "private", end - 1))
    db.conn.execute("INSERT INTO payments VALUES('excluded-a',?,?,?,?)", (UID, 999, "private", start - 1))
    db.conn.execute("INSERT INTO payments VALUES('excluded-b',?,?,?,?)", (UID, 999, "private", end))
    before = db.conn.total_changes
    first = report(setup, "payments")
    assert first["total"] == 15 and first["pages"] == 2 and len(first["items"]) == 12
    assert first["amount"] == "14,19 ₽" and first["items"][0]["source"] == "Telegram / другое"
    last = report(setup, "payments", page=999)
    assert last["page"] == 1 and len(last["items"]) == 3
    assert all(r["source"] == "LavePay" for r in last["items"])
    assert "fixture-private" not in json.dumps(first) and db.conn.total_changes == before


def test_current_payment_queue_and_issue_consistency(setup):
    db, _ = setup
    stamp = now()
    start, _ = month_bounds(current_month())
    for ident, state in ((1, "received"), (2, "received"), (3, "paid"), (4, "received")):
        db.conn.execute("INSERT INTO lave_invoices(id,invoice_id,user_id,payload,amount,usd,status,pay_url,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (ident, f"fixture-private-{ident}", UID, "fixture-private-payload",
                                                     100, "1", state, "fixture-private-url", start - 1))
    db.conn.execute("INSERT INTO payment_jobs(local_id,received_at) VALUES(1,?),(999,?),(3,?)",
                    (min(start - 1, stamp - 3600), stamp, stamp))
    db.conn.execute("INSERT INTO payment_jobs(local_id,status,received_at,applied_at) VALUES(4,'applied',?,?)", (stamp, stamp))
    before = db.conn.total_changes
    d = report(setup, "payments", status="received", month=shift_month(current_month(), -2))
    assert d["scope"] == "current" and d["total"] == 3
    assert next(r for r in d["items"] if r["id"] == "1")["delayed"]
    assert next(r for r in d["items"] if r["id"] == "999")["amount"] is None
    issues = report(setup, "payments", status="issues")
    assert issues["total"] == report(setup)["signals"]["payment_inconsistencies"] == 4
    assert {r["id"] for r in issues["items"]} == {"2", "3", "4", "999"}
    assert next(r for r in issues["items"] if r["id"] == "2")["kind"] == "invoice"
    applied = report(setup, "payments", status="applied")
    assert applied["total"] == 1 and applied["items"][0]["mismatch"]
    assert all("fixture-private" not in json.dumps(x) for x in (d, issues, applied))
    assert db.conn.total_changes == before


def test_withdrawal_scope_and_reserve(setup):
    db, _ = setup
    start, _ = month_bounds(current_month())
    db.conn.execute("UPDATE users SET balance=1000 WHERE id=?", (UID,))
    db.conn.execute("UPDATE users SET balance=-30 WHERE id=99")
    for uid, state, created, resolved in ((UID, "pending", min(start - 1, now() - 3 * 86400), None),
                                          (99, "paid", start, start + 1), (99, "rejected", start, start + 2)):
        db.conn.execute("INSERT INTO withdrawal_requests(user_id,amount,fee,net,method,details,status,reason,"
                        "created_at,resolved_at) "
                        "VALUES(?,300,20,280,'card','fixture-private-card',?,'fixture-private-reason',?,?)",
                        (uid, state, created, resolved))
    before = db.conn.total_changes
    current = report(setup, "withdrawals")
    assert current["total"] == 1 and current["items"][0]["delayed"] and current["scope"] == "current"
    assert current["gross"] == "3 ₽" and current["net"] == "2,80 ₽"
    month = report(setup, "withdrawals", status="all")
    assert month["total"] == 2 and month["scope"] == "month"
    assert report(setup, "withdrawals", status="paid")["total"] == 1
    d = report(setup)
    assert d["reserve"] == "13 ₽" and d["obligations"]["negative_balances"] == "0,30 ₽"
    assert "fixture-private" not in json.dumps(current) + json.dumps(month) and db.conn.total_changes == before


def test_reconciliation_revisions_and_local_activity(setup):
    db, _ = setup
    month = shift_month(current_month(), -1)
    start, _ = month_bounds(month)
    rev = save_cash_entry(db, month, "tgrass", 100, admin_id=ADMIN, expected_revision=0)
    save_cash_entry(db, month, "tgrass", 200, admin_id=ADMIN, expected_revision=rev)
    save_cash_entry(db, month, "client", 0, admin_id=ADMIN, expected_revision=0)
    data = ("entry_id,revision,source,day,category,amount_kop\n"
            f"fixture-private,1,bank,{month}-01,tgrass,250\n").encode()
    with db.tx() as c:
        import_entries(c, parse_csv(data), actor_id=ADMIN, apply=True)
    bid = db.conn.execute("INSERT INTO bots(owner_id,template,token,created_at) VALUES(?,'clicker','private',?)",
                          (UID, start)).lastrowid
    db.conn.execute("INSERT INTO tgrass_ops(bot_id,tg_user_id,offer_id,owner_id,reward_kop,created_at) "
                    "VALUES(?,1,100,?,150,?)", (bid, UID, start))
    db.conn.execute("INSERT INTO unsubscribe_penalties(provider,bot_id,op_id,tg_user_id,offer_key,amount,owner_id,created_at) "
                    "VALUES('tgrass',?,1,1,'fixture-private',200,?,?)", (bid, UID, start))
    db.conn.execute("INSERT INTO boostly_rewards(tg_user_id,task_id,bot_id,owner_id,reward_kop,status,"
                    "confirmed_at,eligible_at,paid_at,publisher_minor,updated_at) VALUES(1,'private',?,?,50,'held',?,?,?,?,?)",
                    (bid, UID, start, start, start, 123, start))
    before = db.conn.total_changes
    d = report(setup, "reconcile", month=month)
    assert d["items"][0]["manual"] == "2 ₽" and d["items"][0]["difference"] == "0,50 ₽"
    client = next(r for r in d["items"] if r["name"] == "Платежи клиентов")
    assert client["manual"] == "0 ₽" and client["imported"] is None and client["difference"] is None
    assert d["history"]["total"] == 3 and d["history"]["items"][1]["previous"] == "1 ₽"
    a = report(setup, "activity", month=month)
    assert a["net"] == "-0,50 ₽" and a["boostly"]["paid"] == "0.0123 USD"
    assert report(setup, month=month)["net"] is None
    assert "fixture-private" not in json.dumps(d) + json.dumps(a) and db.conn.total_changes == before


@pytest.mark.parametrize("args", [{"section": "unknown"}, {"section": []}, {"section": "activity", "page": 0},
                                 {"section": "overview", "status": "all"}, {"section": "payments", "status": "paid"},
                                 {"section": "withdrawals", "page": True}, {"section": "payments", "page": -1},
                                 {"section": "reconcile", "month": "1999-12"}, {"section": "activity", "month": "9999-12"},
                                 {"section": "payments", "uid_override": ADMIN}])
def test_invalid_parameters(setup, args):
    with pytest.raises(ValueError):
        report(setup, **args)


@pytest.mark.parametrize("section", ["overview", "payments", "withdrawals", "reconcile", "activity"])
def test_main_admin_only(setup, section):
    db, cfg = setup
    save_grant(db, cfg, ADMIN, UID, ALL, 0, None)
    with pytest.raises(miniapp_views.AccessDenied):
        report(setup, section, uid=UID)
    cfg.admin_ids.clear()
    with pytest.raises(miniapp_views.AccessDenied):
        report(setup, section)


async def test_real_http_finance_routes(setup):
    db, cfg = setup

    async def gate(_uid):
        return True

    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate))) as client:
        for section in ("overview", "payments", "withdrawals", "reconcile", "activity"):
            for uid, expected in ((ADMIN, 200), (UID, 403)):
                body = {"init_data": signed(uid), "view": "admin_finance", "section": section}
                r = await client.post("/miniapp/api", json=body, headers={"Origin": ORIGIN})
                assert r.status == expected, await r.text()
                assert r.headers["Cache-Control"] == "no-store, private"
        cfg.admin_ids.clear()
        r = await client.post("/miniapp/api", json={"init_data": signed(ADMIN), "view": "admin_finance"},
                              headers={"Origin": ORIGIN})
        assert r.status == 403
