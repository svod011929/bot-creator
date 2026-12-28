"""Шаблон «Цифровой магазин» (digishop): цена, схема, оплата ключом магазина владельца, атомарная выдача."""
from __future__ import annotations

import inspect
import json
import re
import time
from pathlib import Path

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from child import digishop_store as store
from child import templates
from child.core import ChildApp
from child.db import ChildDB
from child.files import read_config, write_config
from child.templates import digishop
from creator.config import MONEY_KEYS, PRICE_DEFAULTS, PRICE_KEYS
from creator.digishop_invoices import DigishopInvoiceService, child_flags, shop_ready
from creator.lavepay import LavePayError
from creator.lavepay_signup import LAVEPAY_SIGNUP_URL
from creator.secretbox import box_for, encrypt
from tests.conftest import cb_update, msg_update
from tests.test_child_bots import A, B, make
from tests.test_creator_flow import ADMIN, OWNER, TOKEN, env  # noqa: F401

OWNER_KEY = "LAVE-77-ds8Vn3pQyyyyyyyyyyyyyyyyyyy"
HIDDEN = f'<a href="{LAVEPAY_SIGNUP_URL}">'
DASHES = ("\u2014", "\u2013")


# ---------- helpers ----------

class FakeShopClient:
    def __init__(self, *, pay_url="https://pay.example/inv/1", fail=None):
        self.calls: list[tuple] = []
        self.invoices: dict[str, dict] = {}
        self.pay_url = pay_url
        self.fail = fail
        self.closed = 0

    async def create_invoice(self, amount, *, description, order_id, payload="", ttl=3600):
        self.calls.append(("create", amount, description, order_id))
        if self.fail:
            raise self.fail
        inv_id = f"inv{len(self.invoices) + 1}"
        self.invoices[inv_id] = {"id": inv_id, "order_id": order_id, "amount": amount, "currency": "USD",
                                 "status": "active", "pay_url": self.pay_url}
        return dict(self.invoices[inv_id])

    async def get_invoice(self, invoice_id):
        self.calls.append(("get", invoice_id))
        return dict(self.invoices[invoice_id])

    async def close(self):
        self.closed += 1


def child_db(tmp_path: Path) -> ChildDB:
    db = ChildDB(tmp_path / "bot.db")
    store.ensure_schema(db)
    return db


def tables(db) -> set[str]:
    return {r[0] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}


def add_digishop_bot(ctx, owner=OWNER) -> int:
    ctx.db.upsert_user(owner, "shop_owner", "Shop Owner")
    with ctx.db.tx() as c:
        c.execute("INSERT INTO bots(owner_id,template,token,username,title,status,desired,created_at) "
                  "VALUES(?,?,?,?,?,?,1,?)", (owner, "digishop", "77:SHOP", "my_shop_bot", "Shop", "stopped",
                                              int(time.time())))
    return ctx.db.scalar("SELECT MAX(id) FROM bots")


def connect_shop(ctx, bot_id, owner=OWNER, status="active"):
    blob = encrypt(box_for(ctx.cfg.data_dir, ctx.cfg.owner_payout_key or ""), OWNER_KEY)
    ctx.db.upsert_owner_lavepay_shop(bot_id, owner, blob, merchant_id=77, merchant_name="DigiShop",
                                     status=status, payouts_enabled=False, usdt_balance="0")


def inline(m):
    return [b for row in m.reply_markup.inline_keyboard for b in row] if m.reply_markup else []


# ---------- registry and wording ----------

def test_registry_and_settings_have_no_key_or_unused_fields():
    assert "digishop" in [t.key for t in templates.all_infos()]
    info = templates.info("digishop")
    keys = set(info.defaults())
    assert "welcome" in keys and "min_withdraw" in keys
    assert not any("lavepay" in k or "api" in k or "base_url" in k for k in keys)
    assert all("не используется" not in s.label for s in info.settings)
    assert info.setting("min_withdraw").label == "Мин. вывод"


def test_copy_does_not_promise_files_and_has_no_long_dashes():
    info = templates.info("digishop")
    assert "файл" not in info.description.lower()
    from creator.template_selection import DEMO_BOTS, DESCRIPTIONS
    assert "Файлы не продаются" in DESCRIPTIONS["digishop"]
    assert DEMO_BOTS["digishop"] == "DDDShopBot"  # owner-chosen demo bot
    sources = [inspect.getsource(digishop), inspect.getsource(store), DESCRIPTIONS["digishop"]]
    for text in sources:
        assert not any(d in text for d in DASHES)


def test_menu_is_compact():
    assert digishop.menu_rows(None) == [[digishop.BTN_CATALOG, digishop.BTN_MY_ORDERS]]


# ---------- price: not set, not on sale ----------

def test_price_key_has_owner_default_10_rub():
    assert "PRICE_DIGISHOP" in PRICE_KEYS and "PRICE_DIGISHOP" in MONEY_KEYS
    assert PRICE_DEFAULTS["PRICE_DIGISHOP"] == 1000
    from creator.db import DB
    assert "PRICE_DIGISHOP" not in inspect.getsource(DB.migrate_stars_to_rub)


async def test_unpriced_template_cannot_be_ordered(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.prices.pop("PRICE_DIGISHOP", None)  # simulate a template whose price was never set
    assert ctx.price_or_none("PRICE_DIGISHOP") is None
    assert ctx.price_or_none("PRICE_CLICKER") == PRICE_DEFAULTS["PRICE_CLICKER"]
    assert ctx.template_on_sale("digishop") is False
    assert ctx.template_on_sale("clicker") is True
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "🔨 Создать бота"))
    m = session.of(SendMessage)[-1]
    assert "tpl:digishop" not in [b.callback_data for b in inline(m)]
    assert "Цифровой магазин" not in m.text
    await feed(cb_update(OWNER, "tpl:digishop"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Этот шаблон пока недоступен для заказа."
    # a stale draft cannot be paid either
    ctx.db.change_balance(OWNER, 10**7, "topup", "test")
    draft = ctx.db.create_draft(OWNER, "digishop", TOKEN, "my_shop_bot", "Shop")
    assert ctx.expected_amount(OWNER, f"create:{draft}") == (None, "Шаблон пока недоступен для заказа")
    before = ctx.db.user(OWNER)["balance"]
    assert await ctx.create_bot_from_balance(OWNER, draft) is None
    assert ctx.db.user(OWNER)["balance"] == before
    assert ctx.db.scalar("SELECT COUNT(*) FROM bots WHERE template='digishop'") == 0


async def test_owner_set_price_opens_template(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.kv_set("price:PRICE_DIGISHOP", "12345")
    assert ctx.template_on_sale("digishop") is True
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "🔨 Создать бота"))
    m = session.of(SendMessage)[-1]
    assert "tpl:digishop" in [b.callback_data for b in inline(m)]
    await feed(cb_update(OWNER, "tpl:digishop"))
    text = session.of(EditMessageText)[-1].text
    assert "123,45 ₽" in text and "👀 Демо: @DDDShopBot" in text
    assert "https://t.me/DDDShopBot" in [b.url for b in inline(session.of(EditMessageText)[-1])]


async def test_admin_prices_show_unset_price(env):  # noqa: F811
    ctx, feed, session = env
    ctx.cfg.prices.pop("PRICE_DIGISHOP", None)
    await feed(msg_update(ADMIN, "/start"))
    await feed(cb_update(ADMIN, "a:prices"))
    await feed(cb_update(ADMIN, "a:tariff:0"))
    labels = [b.text for b in inline(session.of(EditMessageText)[-1])]
    assert "Шаблон «Цифровой магазин», ₽: не задана" in labels
    await feed(cb_update(ADMIN, "a:price:PRICE_DIGISHOP"))
    assert "Сейчас: <b>не задана</b>" in session.of(EditMessageText)[-1].text


# ---------- admin bots filter ----------

async def test_admin_bot_filters_have_labels_and_compact_rows(env):  # noqa: F811
    from creator.handlers.admin import BOT_FILTER_LABEL, BOT_FILTERS
    assert set(BOT_FILTERS) <= set(BOT_FILTER_LABEL)
    ctx, feed, session = env
    add_digishop_bot(ctx)
    await feed(msg_update(ADMIN, "/start"))
    for flt in ("all", "digishop"):
        await feed(cb_update(ADMIN, f"a:bots:0:{flt}"))
        m = session.of(EditMessageText)[-1]
        assert "Боты" in m.text
        assert all(len(row) <= 4 for row in m.reply_markup.inline_keyboard)
    assert "магазин" in m.text and "@my_shop_bot" in str(m.reply_markup)
    await feed(cb_update(ADMIN,"a:filter:bots:0:digishop"))
    m=session.of(EditMessageText)[-1]
    filter_cbs = [b.callback_data for r in m.reply_markup.inline_keyboard[:-1] for b in r]
    assert m.reply_markup.inline_keyboard[-1][0].callback_data=="a:bots:0:digishop"
    assert filter_cbs == [f"a:bots:0:{f}" for f in BOT_FILTERS]


# ---------- schema only for digishop ----------

def test_tables_only_for_digishop(tmp_path, bot):
    plain = ChildDB(tmp_path / "plain.db")
    assert "shop_orders" not in tables(plain)
    clicker_dir = tmp_path / "c"
    clicker, _ = make(clicker_dir, "clicker", bot)
    assert not {"shop_products", "shop_orders"} & tables(clicker.db)
    shop_dir = tmp_path / "s"
    shop, _ = make(shop_dir, "digishop", bot)
    assert {"shop_products", "shop_orders"} <= tables(shop.db)
    store.ensure_schema(shop.db)  # idempotent
    store.ensure_schema(shop.db)
    cols = {r["name"] for r in shop.db.all("PRAGMA table_info(shop_orders)")}
    assert {"user_id", "product_id", "price_cents", "status", "invoice_id", "pay_url"} <= cols


# ---------- payment flow ----------

def test_parse_price_limits():
    assert store.parse_price("4,99") == 499
    assert store.parse_price("0.10") == 10
    assert store.usd(499) == "4.99" and store.usd(10) == "0.10"
    for bad in ("0.09", "0", "-1", "abc", "1.001", "10000.01", "nan", "inf"):
        with pytest.raises(ValueError):
            store.parse_price(bad)


def test_purchase_refused_politely_without_shop(tmp_path, bot):
    app, _ = make(tmp_path, "digishop", bot)
    pid = store.add_product(app.db, "Key", "", 499, "SECRET-CODE")
    error, order = digishop.start_purchase(app, A, pid)
    assert error == digishop.NOT_READY_USER and order is None
    assert app.db.scalar("SELECT COUNT(*) FROM shop_orders") == 0


async def test_child_config_gets_only_boolean_flag(env, tmp_path):  # noqa: F811
    ctx, feed, session = env
    bot_id = add_digishop_bot(ctx)
    d = ctx.sup.write_files(bot_id)
    assert read_config(d)["digishop_pay_ready"] is False
    connect_shop(ctx, bot_id)
    assert shop_ready(ctx.db, bot_id) and child_flags(ctx.db, bot_id) == {"digishop_pay_ready": True}
    d = ctx.sup.write_files(bot_id)
    raw = (d / "config.json").read_text(encoding="utf-8")
    assert json.loads(raw)["digishop_pay_ready"] is True
    assert "LAVE-" not in raw and "ds8Vn" not in raw and "key_blob" not in raw
    settings = d / "settings.json"
    assert not settings.exists() or "LAVE-" not in settings.read_text(encoding="utf-8")
    # shop of a previous owner does not count
    ctx.db.update_bot(bot_id, owner_id=OWNER + 1)
    assert shop_ready(ctx.db, bot_id) is False


async def _service(ctx, client):
    async def factory(bot_id):
        return client
    return DigishopInvoiceService(ctx, client_factory=factory)


async def test_invoice_created_with_owner_shop_and_delivered_once(env, bot):  # noqa: F811
    ctx, feed, session = env
    bot_id = add_digishop_bot(ctx)
    connect_shop(ctx, bot_id)
    d = ctx.sup.write_files(bot_id)
    app = ChildApp(d)
    pid = store.add_product(app.db, "Game key", "Steam", 499, "KEY-123-<b>")
    error, order = digishop.start_purchase(app, A, pid)
    assert error is None and order["status"] == store.ST_NEW
    again_error, again = digishop.start_purchase(app, A, pid)
    assert again["id"] == order["id"]  # one open order per product

    client = FakeShopClient()
    service = await _service(ctx, client)
    await service.poll_once()
    assert client.calls[0] == ("create", "4.99", "Game key", f"ds-{bot_id}-{order['id']}")
    row = store.order_for(app.db, order["id"], A)
    assert row["status"] == store.ST_PENDING and row["pay_url"] == "https://pay.example/inv/1"

    text, kb, delivered = await digishop.check_order(app, A, order["id"])
    assert delivered is None and any(b.url == "https://pay.example/inv/1" for b in kb.inline_keyboard[0])
    # another user cannot see or claim this order
    assert (await digishop.check_order(app, B, order["id"]))[0] == digishop.ORDER_GONE

    client.invoices[row["invoice_id"]]["status"] = "paid"
    await service.poll_once()
    assert store.order_for(app.db, order["id"], A)["status"] == store.ST_PAID

    first = await digishop.check_order(app, A, order["id"])
    second = await digishop.check_order(app, A, order["id"])
    assert first[2] and "KEY-123-&lt;b&gt;" in first[2]
    assert second[2] is None and digishop.ALREADY_DELIVERED in second[0]
    assert store.order_for(app.db, order["id"], A)["status"] == store.ST_DELIVERED
    assert store.delivered_content(app.db, order["id"], A) == "KEY-123-<b>"
    assert store.delivered_content(app.db, order["id"], B) is None
    service.close()


def test_claim_is_atomic_across_connections(tmp_path):
    db1 = child_db(tmp_path)
    db2 = ChildDB(tmp_path / "bot.db")
    pid = store.add_product(db1, "T", "", 100, "C")
    order, _ = store.create_order(db1, A, pid)
    assert store.mark_invoiced(db1, order["id"], "inv1", None)
    assert store.claim_delivery(db1, order["id"], A) is None  # not paid yet
    assert store.mark_paid(db1, order["id"], "inv1")
    assert not store.mark_paid(db1, order["id"], "inv1")
    wins = [store.claim_delivery(db, order["id"], A) for db in (db1, db2, db1)]
    assert sum(1 for w in wins if w is not None) == 1
    assert store.claim_delivery(db2, order["id"], B) is None


async def test_mismatch_and_errors_never_deliver_or_leak(env):  # noqa: F811
    ctx, feed, session = env
    bot_id = add_digishop_bot(ctx)
    connect_shop(ctx, bot_id)
    d = ctx.sup.write_files(bot_id)
    app = ChildApp(d)
    pid = store.add_product(app.db, "Key", "", 499, "CODE")
    _, order = digishop.start_purchase(app, A, pid)
    client = FakeShopClient()
    service = await _service(ctx, client)
    await service.poll_once()
    inv_id = store.order_for(app.db, order["id"], A)["invoice_id"]
    client.invoices[inv_id].update(status="paid", amount="0.10")
    await service.poll_once()
    assert store.order_for(app.db, order["id"], A)["status"] == store.ST_MISMATCH
    text, _, delivered = await digishop.check_order(app, A, order["id"])
    assert delivered is None and "CODE" not in text

    pid2 = store.add_product(app.db, "Other", "", 200, "CODE2")
    _, order2 = digishop.start_purchase(app, A, pid2)
    failing = FakeShopClient(fail=LavePayError("forbidden", "SECRET PROVIDER TEXT", 403))
    service2 = await _service(ctx, failing)
    await service2.poll_once()
    row = store.order_for(app.db, order2["id"], A)
    assert row["status"] == store.ST_FAILED and row["error"] == "forbidden"
    text, _, _ = await digishop.check_order(app, A, order2["id"])
    assert "SECRET" not in text and "forbidden" not in text
    service.close()
    service2.close()


async def test_new_orders_fail_politely_when_shop_disconnected(env):  # noqa: F811
    ctx, feed, session = env
    bot_id = add_digishop_bot(ctx)
    d = ctx.sup.write_files(bot_id)
    db = child_db(d)
    pid = store.add_product(db, "Key", "", 499, "CODE")
    order, _ = store.create_order(db, A, pid)
    client = FakeShopClient()
    service = await _service(ctx, client)
    await service.poll_once()
    assert client.calls == []
    assert store.order_for(db, order["id"], A)["status"] == store.ST_FAILED
    service.close()


def test_no_pay_button_without_valid_url(tmp_path, bot):
    app, _ = make(tmp_path, "digishop", bot)
    pid = store.add_product(app.db, "Key", "", 499, "CODE")
    order, _ = store.create_order(app.db, A, pid)
    for url in (None, "", "javascript:alert(1)", "http://plain.example/x", "https://bad url"):
        store.mark_invoiced(app.db, order["id"], f"inv-{url}", url) or app.db.exec(
            "UPDATE shop_orders SET pay_url=? WHERE id=?", url, order["id"])
        row = store.order_for(app.db, order["id"], A)
        text, kb = digishop.order_view(app, row)
        assert not any(b.url for r in kb.inline_keyboard for b in r)
        assert "недоступна" in text
    app.db.exec("UPDATE shop_orders SET pay_url='https://pay.example/ok' WHERE id=?", order["id"])
    text, kb = digishop.order_view(app, store.order_for(app.db, order["id"], A))
    assert [b.url for r in kb.inline_keyboard for b in r if b.url] == ["https://pay.example/ok"]


def test_stale_new_orders_expire(tmp_path):
    db = child_db(tmp_path)
    pid = store.add_product(db, "T", "", 100, "C")
    order, _ = store.create_order(db, A, pid)
    assert store.expire_stale_new(db, now_ts=int(time.time()) + store.NEW_ORDER_TTL + 5) == 1
    assert store.order_for(db, order["id"], A)["status"] == store.ST_EXPIRED


# ---------- hidden referral link ----------

def _bare_url_outside_href(text: str) -> bool:
    return LAVEPAY_SIGNUP_URL in re.sub(r'<a href="[^"]*">', "", text)



def test_child_template_does_not_import_creator():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "child"
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            assert all(not n.startswith("creator") for n in names), path


def test_child_connect_hint_hides_referral_link():
    hint = digishop.connect_hint()
    assert HIDDEN in hint and not _bare_url_outside_href(hint)
    assert not any(d in hint for d in DASHES)


async def test_owner_connect_screen_hides_referral_link(env):  # noqa: F811
    ctx, feed, session = env
    bot_id = add_digishop_bot(ctx)
    await feed(msg_update(OWNER, "/start"))
    await feed(cb_update(OWNER, f"b:{bot_id}:g:earn"))
    earn = [b for b in inline(session.of(EditMessageText)[-1])]
    assert any(b.callback_data == f"olp:{bot_id}" and b.text == "💳 LavePay оплата" for b in earn)
    await feed(cb_update(OWNER, f"olp:{bot_id}"))
    text = session.texts()[-1]
    assert "LavePay оплата" in text and HIDDEN in text and not _bare_url_outside_href(text)
    assert "Приём оплаты: выключен" in text
    assert not any(d in text for d in DASHES)
    await feed(cb_update(OWNER, f"olp:{bot_id}:key"))
    prompt = session.of(SendMessage)[-1].text
    assert HIDDEN in prompt and not _bare_url_outside_href(prompt)
    await feed(cb_update(OWNER, f"olp:{bot_id}:rate"))
    assert session.of(AnswerCallbackQuery)[-1].text == "Для магазина это действие недоступно"
    connect_shop(ctx, bot_id)
    await feed(cb_update(OWNER, f"olp:{bot_id}"))
    text = session.texts()[-1]
    assert "DigiShop" in text and "Приём оплаты: включён" in text
    assert "LAVE-" not in text and "ds8Vn" not in text


# ---------- child UI through the dispatcher ----------

async def test_child_catalog_and_admin_are_paged(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    for i in range(7):
        store.add_product(app.db, f"Item {i}", "", 100 + i, f"C{i}")
    await feed(msg_update(A, "/start"))
    menu = session.of(SendMessage)[-1]
    assert [b.text for row in menu.reply_markup.inline_keyboard for b in row][:2] == [digishop.BTN_CATALOG,
                                                                               digishop.BTN_MY_ORDERS]
    await feed(msg_update(A, digishop.BTN_CATALOG))
    m = session.of(SendMessage)[-1]
    buttons = inline(m)
    products = [b for b in buttons if b.callback_data.startswith("ds:p:")]
    assert len(products) == digishop.PER_PAGE
    assert any(b.callback_data == "ds:c:1" for b in buttons)
    await feed(cb_update(A, products[0].callback_data))
    await feed(cb_update(A, "ds:buy:" + products[0].callback_data.split(":")[2]))
    assert session.of(AnswerCallbackQuery)[-1].text == digishop.NOT_READY_USER
    # owner admin list is paged too and shows the connection hint with a hidden link
    session.clear()
    await feed(cb_update(1, "ds:a:0"))
    m = session.of(EditMessageText)[-1] if session.of(EditMessageText) else session.of(SendMessage)[-1]
    assert HIDDEN in m.text
    assert len([b for b in inline(m) if b.callback_data.startswith("ds:ap:")]) == digishop.PER_PAGE
    # non-owner cannot open product admin
    session.clear()
    await feed(cb_update(A, "ds:a:0"))
    assert not session.of(EditMessageText)


async def test_child_buy_when_ready_creates_single_order(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    cfg = read_config(tmp_path)
    cfg["digishop_pay_ready"] = True
    write_config(tmp_path, cfg)
    pid = store.add_product(app.db, "Key", "Desc", 499, "CODE")
    await feed(msg_update(A, "/start"))
    await feed(cb_update(A, f"ds:buy:{pid}"))
    await feed(cb_update(A, f"ds:buy:{pid}"))
    assert app.db.scalar("SELECT COUNT(*) FROM shop_orders WHERE user_id=?", A) == 1
    assert "Счёт готовится" in session.texts()[-1]


async def test_owner_adds_product_via_form(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    await feed(msg_update(1, "/start"))
    await feed(cb_update(1, "ds:add"))
    await feed(msg_update(1, "Premium access"))
    await feed(msg_update(1, "-"))
    await feed(msg_update(1, "0,05"))
    assert "Не получилось прочитать цену" in session.texts()[-1]
    await feed(msg_update(1, "2,50"))
    await feed(msg_update(1, "https://example.com/invite/abc"))
    row = app.db.one("SELECT * FROM shop_products")
    assert row["title"] == "Premium access" and row["price_cents"] == 250 and row["description"] == ""
    assert row["content"] == "https://example.com/invite/abc"


async def test_double_tap_check_sends_content_once(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    pid = store.add_product(app.db, "Key", "", 499, "ONLY-ONCE-CODE")
    order, _ = store.create_order(app.db, A, pid)
    store.mark_invoiced(app.db, order["id"], "inv-x", "https://pay.example/x")
    store.mark_paid(app.db, order["id"], "inv-x")
    await feed(msg_update(A, "/start"))
    session.clear()
    await feed(cb_update(A, f"ds:o:{order['id']}"))
    await feed(cb_update(A, f"ds:o:{order['id']}"))
    sent = [t for t in session.texts() if "ONLY-ONCE-CODE" in t]
    assert len(sent) == 1
    assert digishop.ALREADY_DELIVERED in session.texts()[-1]
    # another user pressing the same button gets nothing
    session.clear()
    await feed(cb_update(B, f"ds:o:{order['id']}"))
    assert not any("ONLY-ONCE-CODE" in t for t in session.texts())
    assert session.of(AnswerCallbackQuery)[-1].text == digishop.ORDER_GONE


async def test_default_price_10_rub_on_sale_and_editable(env):  # noqa: F811
    ctx, feed, session = env
    assert ctx.price_or_none("PRICE_DIGISHOP") == 1000
    assert ctx.template_on_sale("digishop") is True
    await feed(msg_update(ADMIN, "/start"))
    await feed(cb_update(ADMIN, "a:prices"))
    await feed(cb_update(ADMIN, "a:tariff:0"))
    labels = [b.text for b in inline(session.of(EditMessageText)[-1])]
    assert any(lbl.startswith("Шаблон «Цифровой магазин», ₽: 10") for lbl in labels), labels
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "🔨 Создать бота"))
    m = session.of(SendMessage)[-1]
    assert "tpl:digishop" in [b.callback_data for b in inline(m)]


# ---------- regression: «👤 Профиль» молчал из-за </blockquote expandable> ----------

def _telegram_html_ok(text: str) -> bool:
    """Telegram требует закрывающий тег без атрибутов и правильную вложенность."""
    stack = []
    for m in re.finditer(r"<(/?)([a-z-]+)([^>]*)>", text):
        closing, name, attrs = m.groups()
        if closing:
            if attrs.strip() or not stack or stack.pop() != name:
                return False
        else:
            stack.append(name)
    return not stack


def test_ui_details_close_tag_has_no_attributes():
    from child.ui import details as child_details
    from creator.ui import details as creator_details
    for fn in (child_details, creator_details):
        assert fn("x", expandable=True) == "<blockquote expandable>x</blockquote>"
        assert _telegram_html_ok(fn("x", expandable=True))


async def test_profile_and_common_buttons_answer_valid_html(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    pid = store.add_product(app.db, "Key", "Desc", 499, "CODE")
    await feed(msg_update(1, "/start"))
    for who, text in [(A, "/start"), (A, "👤 Профиль"), (A, "💸 Вывод"), (A, digishop.BTN_CATALOG),
                      (A, digishop.BTN_MY_ORDERS), (1, "👤 Профиль"), (1, "⚙️ Админка")]:
        session.clear()
        await feed(msg_update(who, text))
        sent = session.texts()
        assert sent, f"нет ответа на {text}"
        assert all(_telegram_html_ok(t) for t in sent), (text, sent)
    session.clear()
    await feed(msg_update(A, "👤 Профиль"))
    assert "Профиль" in session.texts()[-1] and "Покупок: 0" in session.texts()[-1]
    for data in ("ds:a:0", f"ds:ap:{pid}:0", f"ds:p:{pid}:0"):
        session.clear()
        await feed(cb_update(1, data))
        assert all(_telegram_html_ok(t) for t in session.texts()), (data, session.texts())


async def test_menu_buttons_escape_add_product_form(tmp_path, bot, session):
    app, feed = make(tmp_path, "digishop", bot)
    await feed(msg_update(1, "/start"))
    await feed(cb_update(1, "ds:add"))
    session.clear()
    await feed(msg_update(1, "👤 Профиль"))
    assert app.db.scalar("SELECT COUNT(*) FROM shop_products") == 0
    assert any("Профиль" in t for t in session.texts())
