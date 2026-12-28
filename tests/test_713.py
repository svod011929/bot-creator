import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from child.interface import FILE, Interface, apply, effective, key, load, render, rich_input
from creator.ui import btn, ikb
from tests.conftest import cb_update, msg_update
from tests.test_economics_ui import ADMIN, economic_env, last, paths  # noqa: F401

ICON = "530000000000001"
CUSTOM = dict(type="custom_emoji", offset=0, length=2, custom_emoji_id=ICON)


async def test_publish(economic_env):  # noqa: F811
    ctx, feed, session, _ = economic_env
    for kind, src, value, entities in [
        ("b", "📋 Задания", "🔥", [CUSTOM]),
        (
            "t",
            "👤 Профиль",
            "🔥 Я & ты",
            [
                CUSTOM,
                dict(type="italic", offset=3, length=6),
                dict(type="text_link", url="https://example.org/", offset=3, length=1),
            ],
        ),
    ]:
        for action in (kind, "e:" + key(kind, src)):
            await feed(cb_update(ADMIN, "ux:" + action))
        await feed(msg_update(ADMIN, value, entities=entities))
        assert ICON in last(session).text
        await feed(cb_update(ADMIN, next(x for x in paths(session) if x.startswith("ux:save"))))
    rules = effective(load(ctx.cfg.data_dir / FILE), "id1", "gram")
    m = SendMessage(chat_id=1, text="<b>👤 Профиль</b>", reply_markup=ikb([btn("📋 Задания", "tc:open")]))
    result = apply(m, rules)
    b = result.reply_markup.inline_keyboard[0][0]
    assert b.icon_custom_emoji_id == ICON and b.text == "Задания" and b.callback_data == "tc:open"
    assert '<i><a href="https://example.org/">Я</a> &amp; ты</i>' in result.text
    assert ICON in result.text

    async def send(bot, method):
        if ICON in method.text:
            raise TelegramBadRequest(method=method, message="CUSTOM_EMOJI_INVALID")
        return method

    fallback = await Interface(ctx.cfg.data_dir, "id1", "gram")(send, None, m)
    assert fallback.reply_markup.inline_keyboard[0][0].text == "🔥 Задания"
    assert "🔥" in fallback.text and "<i>" in fallback.text


def test_variable():
    m = msg_update(1, "Счёт {значение}", entities=[dict(type="underline", offset=5, length=10)]).message
    rules = {key("t", "Баланс {значение}"): rich_input(m, "t")}
    assert render("Баланс <b>15</b>", rules) == "Счёт <u>15</u>"
    with pytest.raises(ValueError):
        rich_input(msg_update(1, "🔥🔥", entities=[CUSTOM]).message, "b")
