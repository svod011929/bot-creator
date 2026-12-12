"""Local proxy client for TGrass and PiarFlow.

Provider credentials stay in the constructor process. Children only receive a
per-bot token for this Unix-socket proxy.
"""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

# Must stay a bit above the constructor upstream timeout (creator.sponsor_tasks.UPSTREAM_TIMEOUT).
TIMEOUT = 12.0


class SponsorProxy:
    """One reusable Unix-socket session per child process."""

    def __init__(self, sock: str, token: str, timeout: float = TIMEOUT):
        self.sock = sock
        self.token = token
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any] | None) -> SponsorProxy | None:
        if not cfg:
            return None
        sock = str(cfg.get("sponsor_proxy") or "").strip()
        token = str(cfg.get("sponsor_proxy_token") or "").strip()
        return cls(sock, token) if sock and token else None

    def _sess(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=self.sock), timeout=self.timeout)
        return self._session

    async def post(self, provider: str, path: str, body: dict) -> tuple[int, dict | None, str | None]:
        """(HTTP status, JSON dict | None, error class | None)."""
        try:
            async with self._sess().post(
                f"http://localhost/{provider}{path}",
                json=body,
                headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            ) as response:
                try:
                    data = await response.json(content_type=None)
                except ValueError:
                    data = None
                if response.status != 200:
                    return response.status, None, "http"
                if not isinstance(data, dict):
                    return response.status, None, "bad_json"
                return 200, data, None
        except asyncio.TimeoutError:
            return 0, None, "timeout"
        except (aiohttp.ClientError, OSError):
            return 0, None, "proxy"

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
