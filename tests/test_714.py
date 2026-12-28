from types import SimpleNamespace as NS

from aiogram.methods import SendMessage

from child.emoji_packs import BASE, CACHE, PACKS, read, refresh
from child.emoji_render import button_icon, reload_icons, render_html
from child.files import _atomic_write, write_config
from child.interface import FILE, key
from child.premium_emoji import install_child
from creator.ui import btn, ikb
from tests.test_premium_emoji_7a4 import user


def test_dictionary():
    assert len(BASE) >= 170
    assert all(button_icon(x + " Название") for x in "👤👥📋🚀💰💳🛒🎨🤖")
    assert render_html("<code>👤</code>") == "<code>👤</code>"


async def test_runtime_packs(tmp_path, bot, session):
    class Source:
        async def get_custom_emoji_stickers(self, custom_emoji_ids, request_timeout):
            return [NS(type="custom_emoji", emoji="🍎", custom_emoji_id="5438496463044752972")]

        async def get_sticker_set(self, name, request_timeout):
            return NS(
                sticker_type="custom_emoji",
                name=name,
                stickers=[NS(emoji="🍎", custom_emoji_id="5438496463044752972")] if name == "TwemojiFoods" else [],
            )

    await refresh(Source(), tmp_path, 0)
    assert len(read(tmp_path / CACHE)["packs"]) == len(PACKS)
    directory = tmp_path / "bots" / "1"
    write_config(directory, dict(owner_id=1, template="starbot"))
    state = install_child(bot, directory)
    original = SendMessage(chat_id=2, text="🍎", parse_mode="HTML", reply_markup=ikb([btn("🍎", "rs:tap:x:0")]))
    try:
        for active in (True, False):
            state.observe(user(1, active))
            await bot(original)
            sent = session.of(SendMessage)[-1]
            assert ("tg-emoji" in sent.text) == active
            b = sent.reply_markup.inline_keyboard[0][0]
            assert b.callback_data == "rs:tap:x:0" and bool(b.icon_custom_emoji_id) == active
    finally:
        reload_icons(tmp_path / "absent")


async def test_override_without_premium(tmp_path, bot, session):
    directory = tmp_path / "bots" / "2"
    write_config(directory, dict(owner_id=4, template="starbot"))
    state = install_child(bot, directory)
    state.observe(user(4, False))
    _atomic_write(
        tmp_path / FILE, dict(rev=1, history=[], rules={"all": {key("b", "👤 Профиль"): {"icon": "123", "text": "🔥"}}})
    )
    await bot(SendMessage(chat_id=1, text="👤", reply_markup=ikb([btn("👤 Профиль", "profile")])))
    result = session.of(SendMessage)[-1]
    assert result.text == "👤"
    b = result.reply_markup.inline_keyboard[0][0]
    assert b.text == "🔥 Профиль" and not b.icon_custom_emoji_id
