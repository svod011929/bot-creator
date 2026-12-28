from types import SimpleNamespace as NS

from child.emoji_packs import BASE, PACKS, verify
from child.emoji_render import _BUILTIN
from deploy.update_release import render_env


def test_owner():
    assert "CREATOR_BOT_OWNER_ID" not in render_env("", 8080)
    owner = "CREATOR_BOT_OWNER_ID=12345"
    result = render_env(owner + "\n", 8080)
    assert result.splitlines().count(owner) == 1
    assert render_env(result, 8080) == result


async def test_lookup():
    targets = {k: v["lookup"] for k, v in BASE.items() if "lookup" in v}
    assert len(targets) == 48 and set(targets.values()) <= set(PACKS)
    mapping = {str(1000 + i): k for i, k in enumerate(BASE)}
    packs = {p: {} for p in PACKS}
    for ident, k in mapping.items():
        packs[targets.get(k, PACKS[0])][k] = ident
    seen = set()

    class Bot:
        async def get_custom_emoji_stickers(self, custom_emoji_ids, request_timeout):
            assert 0 < len(custom_emoji_ids) <= 200
            seen.update(custom_emoji_ids)
            return [NS(type="custom_emoji", custom_emoji_id=i, emoji=mapping[i]) for i in custom_emoji_ids if i in mapping]

    result = await verify(Bot(), packs)
    assert not result["missing"]
    assert seen == set(_BUILTIN.values()) | set(mapping)
    assert set(result["verified"].values()) == set(mapping)
    mapping[next(i for i, s in mapping.items() if s == "🍎")] = "🍇"
    assert "🍎" in (await verify(Bot(), packs))["missing"]
