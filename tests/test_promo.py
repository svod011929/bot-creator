"""Cabinet «Продвижение» (cab:promo) screens and Pulsar integration keys."""
from aiogram.methods import EditMessageText

from creator.supervisor import CHILD_ENV_KEYS
from tests.conftest import cb_update, msg_update
from tests.test_creator_flow import ADMIN, OWNER, env  # noqa: F401


def kb(m):
    return [(b.text, b.callback_data) for row in m.reply_markup.inline_keyboard for b in row]


def last(session):
    edits = session.of(EditMessageText)
    return edits[-1]


async def open_cabinet(feed):
    await feed(msg_update(OWNER, "/start"))
    await feed(msg_update(OWNER, "💼 Мой кабинет"))


async def test_cabinet_has_promo_button_and_screen(env):  # noqa: F811
    ctx, feed, session = env
    await open_cabinet(feed)
    cabinet = session.texts()[-1]
    assert "Мой кабинет" in cabinet
    await feed(cb_update(OWNER, "cab:promo"))
    page = last(session)
    assert "🚀 <b>Продвижение</b>" in page.text
    assert "0.01 USDT" in page.text
    assert "Доступно: <b>0 USDT</b>" in page.text
    assert kb(page) == [
        ("📢 Канал", "cab:promo:channel"), ("💬 Чат", "cab:promo:chat"), ("🤖 Бот", "cab:promo:bot"),
        ("📋 Мои заказы", "cab:promo:orders"),
        ("ℹ️ Как это работает", "cab:promo:how"),
        ("⬅️ В кабинет", "cab:main"),
    ]


async def test_promo_how_keeps_approved_terms_and_real_withdraw_methods(env):  # noqa: F811
    ctx, feed, session = env
    await open_cabinet(feed)
    await feed(cb_update(OWNER, "cab:promo:how"))
    text = last(session).text
    assert "<b>85%</b>" in text
    assert "<b>24 ч</b>" in text
    assert "7 дней" in text
    assert "банковскую карту, через СБП или USDT TRC-20" in text
    assert "100 ₽" in text  # WITHDRAW_MIN по умолчанию
    assert "CryptoBot" not in text
    assert "1 USDT" not in text
    assert "—" not in text
    assert kb(last(session)) == [("⬅️ Назад", "cab:promo")]


async def test_promo_how_uses_saved_withdraw_min(env):  # noqa: F811
    ctx, feed, session = env
    ctx.db.kv_set("price:WITHDRAW_MIN", "25000")
    await open_cabinet(feed)
    await feed(cb_update(OWNER, "cab:promo:how"))
    assert "250 ₽" in last(session).text


async def test_promo_stubs_use_known_labels_only(env):  # noqa: F811
    ctx, feed, session = env
    await open_cabinet(feed)
    for kind, label in (("channel", "Канал"), ("chat", "Чат"), ("bot", "Бот"), ("orders", "Мои заказы")):
        await feed(cb_update(OWNER, f"cab:promo:{kind}"))
        page = last(session)
        assert f"🚀 <b>{label}</b>" in page.text
        assert "Раздел в разработке" in page.text
        assert "Ключи интеграций" not in page.text and "админке" not in page.text
        assert kb(page) == [("⬅️ Назад", "cab:promo")]


async def test_promo_stub_unknown_suffix_is_not_reflected(env):  # noqa: F811
    ctx, feed, session = env
    await open_cabinet(feed)
    await feed(cb_update(OWNER, "cab:promo"))
    before = len(session.of(EditMessageText))
    await feed(cb_update(OWNER, "cab:promo:<b>evil</b>"))
    assert len(session.of(EditMessageText)) == before
    assert all("evil" not in t for t in session.texts())


async def test_pulsar_keys_in_admin_list_and_not_in_child_env(env):  # noqa: F811
    from creator.integration_keys import SPECS

    ctx, feed, session = env
    ids = [s.id for s in SPECS]
    assert "pulsar_api" in ids and "pulsar_platform" in ids
    for item in SPECS:
        if item.id.startswith("pulsar"):
            assert item.env_name not in CHILD_ENV_KEYS
    await feed(msg_update(ADMIN, "/start"))
    await feed(cb_update(ADMIN, "ik:home"))
    page = last(session)
    buttons = kb(page)
    assert ("Pulsar Ads API key", "ik:v:pulsar_api") in buttons
    assert ("Pulsar platform_id", "ik:v:pulsar_platform") in buttons
