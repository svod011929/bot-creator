"""Unix-socket proxy for sponsor requests made by child bots.

Children never see TGrass/PiarFlow keys. They call this proxy with a per-bot token;
the constructor adds the bot's provider key and forwards only allowlisted endpoints.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from aiohttp import web

from creator.piarflow import PiarFlowClient, PiarFlowError
from creator.tgrass import TGrassClient, TGrassError

log = logging.getLogger("creator.sponsor_tasks")

SOCK_NAME = "sponsor_tasks.sock"
STATE = web.AppKey("sponsor_state", object)
UPSTREAM_TIMEOUT = 10.0
# Only the endpoints the child gates and voluntary task center actually call.
ALLOWED_PATHS: dict[str, frozenset[str]] = {
    "tgrass": frozenset({"/offers", "/check", "/tasks", "/task-check"}),
    "piarflow": frozenset({"/sponsors", "/sponsors/check"}),
}


def sock_path(cfg) -> Path:
    return Path(cfg.data_dir) / SOCK_NAME


class State:
    def __init__(self, cfg, db, monitor=None):
        self.cfg = cfg
        self.db = db
        self.monitor = monitor
        self.clients: dict[str, object] = {}

    def client(self, provider: str):
        client = self.clients.get(provider)
        if client is None:
            if provider == "tgrass":
                client = TGrassClient("", self.cfg.tgrass_base_url, timeout=UPSTREAM_TIMEOUT)
            else:
                client = PiarFlowClient("", self.cfg.piarflow_base_url, timeout=UPSTREAM_TIMEOUT)
            self.clients[provider] = client
        return client

    async def close(self) -> None:
        for client in self.clients.values():
            await client.close()
        self.clients.clear()


def _error(reason: str, status: int) -> web.Response:
    return web.json_response({"status": "error", "reason": reason}, status=status)


def check_path(provider: str, raw_path: str) -> tuple[str | None, int, str]:
    """(normalized path | None, HTTP status, reason)."""
    allowed = ALLOWED_PATHS.get(provider)
    if allowed is None:
        return None, 404, "unknown_provider"
    path = "/" + raw_path
    if ".." in path or "//" in path or "\\" in path or "%" in path:
        return None, 400, "bad_path"
    if path not in allowed:
        return None, 403, "path_not_allowed"
    return path, 200, ""


def task_center_allowed(db, bot_id: int) -> bool:
    row = db.tgrass(bot_id)
    if not row or row["status"] != "approved" or row["mode"] != "factory" or not row["api_key"]:
        return False
    return not db.one("SELECT 1 FROM tgrass_bots WHERE bot_id!=? AND status='approved' AND api_key=?",
                      bot_id, row["api_key"])


async def _request(request: web.Request) -> web.Response:
    state: State = request.app[STATE]
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if request.match_info["provider"]=="network" and request.match_info["path"]=="offers":
        from creator.ad_network import distribute
        from creator.exchange import MarketDB
        bid=state.db.scalar("SELECT bot FROM net_sites WHERE secret=?",token) if token else None
        if bid is None:
            return _error("unauthorized",404)
        try:
            payload=await request.json()
        except (ValueError,TypeError):
            return _error("bad_json",400)
        uid=payload.get("uid") if isinstance(payload,dict) else None
        if type(uid) is not int or not 0<uid<2**52:
            return _error("bad_user",400)
        if payload.get("op") is True:
            from creator.op22 import check
            return web.json_response({"url":await check(state,MarketDB(state.db),bid,uid)})
        return web.json_response({"offers":distribute(MarketDB(state.db),bid,uid)})
    bot_id = state.db.sponsor_proxy_bot(token) if token else None
    if bot_id is None:
        return _error("unauthorized", 404)
    bot = state.db.bot(bot_id)
    if not bot or bot["deleted"]:
        return _error("unauthorized", 404)
    provider = request.match_info["provider"]
    path, status, reason = check_path(provider, request.match_info["path"])
    if path is None:
        log.warning("sponsor proxy rejected bot=%s provider=%s reason=%s", bot_id, provider[:20], reason)
        return _error(reason, status)
    row = state.db.tgrass(bot_id) if provider == "tgrass" else state.db.pf(bot_id)
    if not row or row["status"] != "approved" or not row["api_key"]:
        return _error("not_approved", 403)
    if provider == "tgrass" and path in ("/tasks", "/task-check") and not task_center_allowed(state.db, bot_id):
        return _error("tasks_require_individual_key", 403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _error("bad_json", 400)
    if not isinstance(body, dict):
        return _error("bad_json", 400)
    body.pop("bot_id", None)
    try:
        if provider == "tgrass":
            data = await state.client("tgrass").request("POST", "/check" if path == "/task-check" else path,
                                                        row["api_key"], body)
        else:
            data = await state.client("piarflow").request("POST", path, body, auth=row["api_key"])
    except (TGrassError, PiarFlowError) as exc:
        if state.monitor is not None:
            state.monitor.provider_result(provider, "error")
        log.info("sponsor proxy upstream error bot=%s provider=%s path=%s status=%s",
                 bot_id, provider, path, getattr(exc, "status", 0))
        return _error("provider_error", 502)
    if state.monitor is not None:
        state.monitor.provider_result(provider, "ok" if isinstance(data, dict) else "error")
    return web.json_response(data if isinstance(data, dict) else {})


def build_app(cfg, db, monitor=None) -> web.Application:
    app = web.Application(client_max_size=256 * 1024)
    app[STATE] = State(cfg, db, monitor)
    app.router.add_post("/{provider}/{path:.*}", _request)
    return app


async def start_proxy(cfg, db, monitor=None) -> web.AppRunner:
    path = sock_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    runner = web.AppRunner(build_app(cfg, db, monitor), access_log=None)
    await runner.setup()
    await web.UnixSite(runner, str(path)).start()
    os.chmod(path, 0o600)
    return runner


async def stop_proxy(runner: web.AppRunner | None, cfg=None) -> None:
    if runner is None:
        return
    await runner.app[STATE].close()
    await runner.cleanup()
    if cfg is not None and sock_path(cfg).exists():
        sock_path(cfg).unlink()
