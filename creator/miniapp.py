"""Opt-in Telegram Mini App with scoped, confirmed admin edits. Loopback by default."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable
from urllib.parse import parse_qsl, urlsplit

from aiohttp import web

from child.design import DesignError
from creator import (
    crm,
    miniapp_admin_runtime,
    miniapp_analytics,
    miniapp_design,
    miniapp_manage,
    miniapp_runtime,
    miniapp_security,
    miniapp_settings,
    miniapp_views,
    platform_config,
    staff_access,
)

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB
    from creator.ops_monitor import OpsMonitor
    from creator.supervisor import Supervisor

log = logging.getLogger(__name__)
PATH = "/miniapp/"
ASSETS = Path(__file__).with_name("miniapp_static")
TTL = 900
MAX_INIT = 12_288
MAX_BODY = 24_576
MAX_UID = 2**52 - 1
MAX_TRACKED = 4096
LIMIT = 60
WINDOW = 60
GateCheck = Callable[[int], Awaitable[bool]]


class InvalidAuth(ValueError):
    pass


def public_url(raw: str) -> str:
    """Only a dedicated HTTPS origin and fixed app path; no credentials, query or fragment."""
    if not isinstance(raw, str) or not re.fullmatch(r"https://[a-zA-Z0-9.-]+/miniapp/", raw):
        return ""
    host = urlsplit(raw).hostname or ""
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or not labels[-1].isalpha()
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in labels)):
        return ""
    return f"https://{host}{PATH}"


def launch_url(cfg: Config, ready: bool) -> str:
    return public_url(cfg.miniapp_url) if ready and 1 <= cfg.miniapp_port <= 65535 else ""


def verify_init_data(raw: str, token: str, *, now: int | None = None) -> int:
    """Telegram HMAC validation: all fields except hash, freshness and strict identity."""
    if (not isinstance(raw, str) or not raw or len(raw) > MAX_INIT or not token
            or re.search(r"%(?![0-9a-fA-F]{2})", raw)):
        raise InvalidAuth
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=40)
        fields = dict(pairs)
        if len(pairs) != len(fields) or any(not re.fullmatch(r"[a-zA-Z0-9_]+", k) or "\n" in v or "\r" in v
                                             for k, v in pairs):
            raise InvalidAuth
        supplied = fields.pop("hash", "")
        if not re.fullmatch(r"[0-9a-f]{64}", supplied):
            raise InvalidAuth
        check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied, expected):
            raise InvalidAuth
        stamp = fields["auth_date"]
        if not re.fullmatch(r"[0-9]{1,12}", stamp):
            raise InvalidAuth
        clock = int(time.time()) if now is None else now
        if not clock - TTL <= int(stamp) <= clock + 30:
            raise InvalidAuth
        if fields.get("chat_type", "private") not in {"private", "sender"} or "chat" in fields or "receiver" in fields:
            raise InvalidAuth
        user = json.loads(fields["user"])
        if not isinstance(user, dict):
            raise InvalidAuth
        uid = user.get("id")
        if type(uid) is not int or not 1 <= uid <= MAX_UID or user.get("is_bot", False) is not False:
            raise InvalidAuth
        return uid
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise InvalidAuth from None


class RateLimit:
    def __init__(self) -> None:
        self.entries: OrderedDict[int, tuple[int, int]] = OrderedDict()

    def accept(self, uid: int, now: int) -> bool:
        start, count = self.entries.get(uid, (now, 0))
        if now - start >= WINDOW:
            start, count = now, 0
        if count >= LIMIT:
            return False
        self.entries[uid] = (start, count + 1)
        self.entries.move_to_end(uid)
        if len(self.entries) > MAX_TRACKED:
            self.entries.popitem(last=False)
        return True


HEADERS = {
    "Cache-Control": "no-store, private",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; "
                               "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'self' https://web.telegram.org; object-src 'none'",
}


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


@web.middleware
async def protected_headers(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        response = _error(exc.status, "Запрос не поддерживается.")
    except Exception:  # noqa: BLE001 - never emit input, token, SQL or traceback to access logs
        log.warning("Mini App request failed")
        response = _error(503, "Данные временно недоступны. Попробуйте позже.")
    response.headers.update(HEADERS)
    return response


class CreatorTitle:
    """One public Telegram display name per instance. Never return other profile fields."""
    def __init__(self, profile, refresh):
        self.name = self.display(profile) or "Креатор"
        self.refresh = refresh
        self.next_check = time.monotonic() + 60

    @staticmethod
    def display(profile):
        return " ".join((getattr(profile, "first_name", "") or "").split())[:128]

    async def get(self):
        if self.refresh and time.monotonic() >= self.next_check:
            # Claim the refresh before awaiting so concurrent visitors use the last valid name.
            self.next_check = time.monotonic() + 60
            try:
                profile = await asyncio.wait_for(self.refresh(), timeout=2)
                self.name = self.display(profile) or self.name
            except Exception:
                pass  # Telegram may be unavailable. Keep the last known public display name.
        return self.name


def make_app(db: DB, cfg: Config, gate_check: GateCheck, *, supervisor: Supervisor | None = None,
             ops: OpsMonitor | None = None, profile=None, refresh_profile=None) -> web.Application:
    """Single POST endpoint, fixed response shapes; access is re-checked after awaits."""
    url = public_url(cfg.miniapp_url)
    if not url or not cfg.bot_token:
        raise ValueError("Mini App configuration is invalid")
    origin = url.removesuffix(PATH)
    limiter = RateLimit()
    from creator.rs29_mt import Logins
    logins = Logins()
    manager = miniapp_manage.Manager()
    runtime = miniapp_runtime.Manager(supervisor)
    admin_runtime = miniapp_admin_runtime.Manager(supervisor)
    designer = miniapp_design.Manager(supervisor)
    slots = asyncio.Semaphore(8)
    reports = miniapp_analytics.ReportPool()
    app = web.Application(client_max_size=MAX_BODY, middlewares=[protected_headers])
    types = {"index.html": "text/html", "app.js": "application/javascript", "style.css": "text/css"}
    types.update({"rs29.html": "text/html", "rs29.js": "application/javascript", "rs29.css": "text/css"})
    assets = {name: (ASSETS / name).read_bytes() for name in types}

    title = CreatorTitle(profile, refresh_profile)

    async def static(request):
        name = request.match_info.get("asset", "index.html")
        if name not in types:
            raise web.HTTPNotFound
        content = assets[name]
        if name == "index.html":
            content = content.replace("Креатор".encode(), html.escape(await title.get()).encode())
        return web.Response(body=content, content_type=types[name], charset="utf-8")

    async def api(request):
        if request.headers.get("Origin") != origin or request.content_type != "application/json":
            return _error(403, "Откройте веб-кабинет из Telegram.")
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            return _error(400, "Некорректный запрос.")
        if not isinstance(body, dict):
            return _error(400, "Некорректный запрос.")
        try:
            raw = body.pop("init_data", None)
            uid = verify_init_data(raw, cfg.bot_token)
        except InvalidAuth:
            return _error(401, "Сессия истекла или не подтверждена. Закройте и снова откройте кабинет в Telegram.")
        if not limiter.accept(uid, int(time.monotonic())) or slots.locked():
            return _error(429, "Слишком много запросов. Повторите позже.")
        try:
            async with slots:
                admin = miniapp_views.authorize(db, cfg, uid)
                if not admin:
                    try:
                        member = await asyncio.wait_for(gate_check(uid), timeout=6)
                    except Exception:  # noqa: BLE001 - membership failures fail closed
                        member = False
                    if member is not True:
                        return _error(403, "Проверьте обязательную подписку в чате с креатором.")
                if request.path == PATH + "rs29":
                    result = await logins.handle(cfg, db, uid, body, lambda: verify_init_data(raw, cfg.bot_token))
                elif request.path == PATH + "manage":
                    if not admin:
                        raise miniapp_views.AccessDenied
                    result = manager.handle(db, cfg, uid, body, hashlib.sha256(raw.encode()).hexdigest())
                elif request.path == PATH + "analytics":
                    try:
                        verify_init_data(raw, cfg.bot_token)
                    except InvalidAuth:
                        return _error(401, "Сессия истекла. Закройте и снова откройте кабинет в Telegram.")
                    report_input, row = miniapp_analytics.prepare_report(db, cfg, uid, body)
                    calculated = await reports.run(report_input)
                    # The read now awaits: verify the signed session and ownership again.
                    try:
                        verify_init_data(raw, cfg.bot_token)
                    except InvalidAuth:
                        return _error(401, "Сессия истекла. Закройте и снова откройте кабинет в Telegram.")
                    result = miniapp_analytics.finish_report(db, cfg, report_input, row, calculated)
                elif request.path in {PATH + "runtime", PATH + "design", PATH + "admin-runtime"}:
                    # No authorization derived from the URL or body. Verify freshness again after gate awaits.
                    try:
                        verify_init_data(raw, cfg.bot_token)
                    except InvalidAuth:
                        return _error(401, "Сессия истекла. Закройте и снова откройте кабинет в Telegram.")
                    session = hashlib.sha256(raw.encode()).hexdigest()
                    if request.path == PATH + "design":
                        result = designer.handle(db, cfg, uid, body, session)
                    elif request.path == PATH + "admin-runtime":
                        result = await admin_runtime.handle(db, cfg, uid, body, session)
                    else:
                        result = await runtime.handle(db, cfg, uid, body, session)
                else:
                    result = miniapp_views.project(db, cfg, uid, body, ops=ops, supervisor=supervisor)
                return web.json_response(result, dumps=lambda x: json.dumps(x, ensure_ascii=False))
        except miniapp_analytics.ReportBusy:
            return _error(429, "Отчёты заняты. Повторите позже.")
        except (miniapp_views.AccessDenied, LookupError):
            return _error(403, "Доступ ограничен. Откройте /start в личном чате с креатором.")
        except (miniapp_manage.Conflict, miniapp_runtime.Conflict, crm.CRMError, platform_config.PolicyError, DesignError,
                miniapp_settings.SettingsError, miniapp_security.SecurityError, staff_access.GrantError) as exc:
            return _error(409, str(exc))
        except (miniapp_views.InvalidRequest, ValueError, TypeError):
            return _error(400, "Некорректные параметры запроса.")

    async def close_reports(_app):
        await logins.close()
        await reports.close()

    app.on_cleanup.append(close_reports)
    app.router.add_get(PATH, static)
    app.router.add_get(PATH + "{asset:app\\.js|style\\.css}", static)
    app.router.add_get(PATH + r"{asset:rs29\.(?:html|js|css)}", static)
    app.router.add_post(PATH + "rs29", api)
    app.router.add_post(PATH + "api", api)
    app.router.add_post(PATH + "manage", api)
    app.router.add_post(PATH + "runtime", api)
    app.router.add_post(PATH + "admin-runtime", api)
    app.router.add_post(PATH + "design", api)
    app.router.add_post(PATH + "analytics", api)
    return app


async def start(db: DB, cfg: Config, gate_check: GateCheck, *, supervisor: Supervisor | None = None,
                ops: OpsMonitor | None = None, profile=None, refresh_profile=None) -> web.AppRunner:
    """An external proxy requires a private allocation and explicit opt-in."""
    if not 1 <= cfg.miniapp_port <= 65535:
        raise ValueError("Invalid Mini App port")
    application = make_app(db, cfg, gate_check, supervisor=supervisor, ops=ops,
                           profile=profile, refresh_profile=refresh_profile)
    runner = web.AppRunner(application, access_log=None, shutdown_timeout=8)
    await runner.setup()
    try:
        host = "0.0.0.0" if os.environ.get("PTERO_PRIVATE_PROXY") == "1" else "127.0.0.1"
        await web.TCPSite(runner, host, cfg.miniapp_port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
