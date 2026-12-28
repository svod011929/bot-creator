"""Retired MGRAM task hub. Partner API broadcast registration is independent."""
from __future__ import annotations


def persist_hub_key(cfg, key: str) -> str:
    return "retired"


async def ensure_hub_key(cfg, *, bot_token: str = "", owner_id: int = 0, factory=None) -> str:
    return "retired"
