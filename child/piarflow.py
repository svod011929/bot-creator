"""Задания PiarFlow в дочернем боте: спонсоры из POST /sponsors и проверка POST /sponsors/check.

Бот подключён к PiarFlow по своему Telegram-токену (POST /v1/traffic_bot/add в конструкторе),
поэтому в /sponsors передаются только user_id и chat_id. Засчитывается только ссылка, которую бот
сам показал пользователю невыполненной и которая затем вернулась со статусом «subscribed».
«not_counted» (выполнено, но PiarFlow не заплатил) помечается и владельцу не оплачивается.
Записи попадают в таблицу pf_done, откуда их забирает конструктор.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

import aiohttp

from child import sponsor_log as slog
from child.db import ChildDB
from child.sponsor_proxy import SponsorProxy
from child.sponsor_rotation import BatchResult, SponsorOffer, link_identity, select_offers, unavailable_http

if TYPE_CHECKING:
    from aiogram.types import InlineKeyboardMarkup, User

log = logging.getLogger("child.piarflow")

PASS_TTL = 600        # прошёл задания — не беспокоим 10 минут
NO_TASKS_TTL = 300    # заданий нет — повторный запрос через 5 минут
ERROR_TTL = 120       # PiarFlow недоступен — пропускаем пользователя 2 минуты
CHECK_CB = "pf_chk"
DONE_STATUSES = ("subscribed", "not_counted")
_NET = "piarflow"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pf_shown (
    user_id INTEGER NOT NULL,
    link TEXT NOT NULL,
    shown_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, link)
);
CREATE INDEX IF NOT EXISTS ix_pf_shown_at ON pf_shown(shown_at);
CREATE TABLE IF NOT EXISTS pf_done (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    link TEXT NOT NULL,
    counted INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    UNIQUE (user_id, link)
);
CREATE TABLE IF NOT EXISTS sponsor_gate_reset (
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    reset_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, provider)
);
"""


class PiarFlowGate:
    def __init__(self, api_key: str, db: ChildDB, base_url: str = "https://piarflow.com/v1",
                 timeout: float = 10, max_sponsors: int = 0, proxy_cfg: dict | None = None):
        self.api_key = api_key
        self.proxy = SponsorProxy.from_cfg(proxy_cfg)
        self.db = db
        self.base_url = (base_url or "https://piarflow.com/v1").rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.max_sponsors = max_sponsors
        self._session: aiohttp.ClientSession | None = None
        self._pass_until: dict[int, float] = {}
        self._pending: dict[int, list[str]] = {}
        self._pass_limit = 5000
        with db.lock:
            db.conn.executescript(SCHEMA)
            db.conn.execute(
                "CREATE TABLE IF NOT EXISTS sponsor_gate_reset ("
                "user_id INTEGER NOT NULL, provider TEXT NOT NULL, reset_at INTEGER NOT NULL, "
                "PRIMARY KEY (user_id, provider))")


    def _remember_pass(self, uid: int, until: float) -> None:
        if len(self._pass_until) >= self._pass_limit:
            now = time.time()
            self._pass_until = {k: v for k, v in self._pass_until.items() if v > now}
            if len(self._pass_until) >= self._pass_limit:
                items = sorted(self._pass_until.items(), key=lambda kv: kv[1])
                self._pass_until = dict(items[-(self._pass_limit - 1):])
        self._pass_until[uid] = until

    def _remember_pending(self, uid: int, left: list[str]) -> None:
        """Write into the cache. Must not call itself."""
        if len(self._pending) >= self._pass_limit:
            overflow = len(self._pending) - self._pass_limit + 1
            for key in list(self._pending)[:overflow]:
                self._pending.pop(key, None)
        self._pending[uid] = left

    async def _post(self, path: str, body: dict) -> tuple[int, dict | None, int]:
        """(HTTP-статус, JSON|None, duration_ms). Успешный done-лог — на стороне вызывающего."""
        if self.proxy is not None:
            slog.log_start(log, _NET, path)
            t0 = time.monotonic()
            status, data, err = await self.proxy.post("piarflow", path, body)
            ms = int((time.monotonic() - t0) * 1000)
            if err:
                slog.log_done(log, _NET, path, http_status=status, duration_ms=ms, error=err)
            return status, data, ms
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        slog.log_start(log, _NET, path)
        t0 = time.monotonic()
        try:
            async with self._session.post(self.base_url + path, json=body, headers={
                    "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}) as r:
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = None
                ms = int((time.monotonic() - t0) * 1000)
                if r.status != 200 or not isinstance(data, dict):
                    err = "bad_json" if r.status == 200 else "http"
                    slog.log_done(log, _NET, path, http_status=r.status, duration_ms=ms, error=err)
                    return r.status, None, ms
                return r.status, data, ms
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            ms = int((time.monotonic() - t0) * 1000)
            slog.log_done(log, _NET, path, http_status=0, duration_ms=ms, error=slog.classify_exc(e))
            return 0, None, ms

    async def close(self) -> None:
        if self.proxy is not None:
            await self.proxy.close()
        if self._session and not self._session.closed:
            await self._session.close()

    @staticmethod
    def _items(data: dict | None) -> list[tuple[str, str]]:
        out = []
        for s in (data or {}).get("sponsors") or []:
            if isinstance(s, dict) and str(s.get("link") or "").startswith("http"):
                out.append((str(s["link"]), str(s.get("status") or "")))
        return out

    def _was_shown(self, uid: int, link: str) -> bool:
        return self.db.one("SELECT 1 FROM pf_shown WHERE user_id=? AND link=?", uid, link) is not None

    def _is_done(self, uid: int, link: str) -> bool:
        return self.db.one("SELECT 1 FROM pf_done WHERE user_id=? AND link=?", uid, link) is not None

    def _mark_shown(self, uid: int, links: list[str]) -> None:
        ts = int(time.time())
        with self.db.lock:
            for link in links:
                self.db.exec("INSERT OR IGNORE INTO pf_shown(user_id,link,shown_at) VALUES(?,?,?)", uid, link, ts)

    def _mark_done(self, uid: int, items: list[tuple[str, str]]) -> None:
        ts = int(time.time())
        for link, status in items:
            if status in DONE_STATUSES and self._was_shown(uid, link):
                self.db.exec("INSERT OR IGNORE INTO pf_done(user_id,link,counted,created_at) VALUES(?,?,?,?)",
                             uid, link, 1 if status == "subscribed" else 0, ts)

    async def _verify(self, uid: int, links: list[str]) -> list[tuple[str, str]] | None:
        http_status, data, ms = await self._post("/sponsors/check", {"user_id": uid, "links": links})
        if data is None:
            return None
        items = self._items(data)
        self._mark_done(uid, items)
        slog.log_done(
            log, _NET, "/sponsors/check", http_status=http_status, duration_ms=ms,
            tasks=len(items), statuses=slog.status_counts(s for _, s in items),
            result="verified",
        )
        return items

    @staticmethod
    def _rotation_items(data: dict | None) -> dict[str, str] | None:
        if not isinstance(data, dict) or data.get("status") != "ok":
            return None
        rows = data.get("sponsors")
        if not isinstance(rows, list) or len(rows) > 500:
            return None
        items: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict) or link_identity(row.get("link")) is None:
                return None
            link, status = row["link"], row.get("status")
            if status not in (*DONE_STATUSES, "unsubscribed") or (link in items and items[link] != status):
                return None
            items[link] = status
        return items

    async def _rotation_verify_links(self, uid: int, links: list[str]) -> tuple[dict[str, str] | None, bool]:
        status, data, ms = await self._post("/sponsors/check", {"user_id": uid, "links": links})
        items = self._rotation_items(data)
        if items is None or set(items) - set(links):
            return None, unavailable_http(status)
        self._mark_done(uid, list(items.items()))
        slog.log_done(log, _NET, "/sponsors/check", http_status=status, duration_ms=ms, tasks=len(items),
                      statuses=slog.status_counts(items.values()), result="verified")
        return items, False

    async def rotation_fetch(self, u: User, limit: int) -> BatchResult:
        uid = int(u.id)
        status, data, ms = await self._post("/sponsors", {"user_id": uid, "chat_id": uid, "max_sponsors": limit})
        items = self._rotation_items(data)
        if items is None:
            if data is None and status in (403, 404):
                return BatchResult("empty")
            return BatchResult("error", unavailable=unavailable_http(status))
        old = [link for link, state in items.items() if state in DONE_STATUSES
               and self._was_shown(uid, link) and not self._is_done(uid, link)]
        if old:
            await self._rotation_verify_links(uid, old[:limit])
        candidates = [SponsorOffer(link, link, "🤖 Запустить бота" if "?start=" in link else "📢 Подписаться")
                      for link, state in items.items() if state == "unsubscribed"]
        selected = select_offers(candidates, limit)
        self._mark_shown(uid, [o.link for o in selected])
        slog.log_done(log, _NET, "/sponsors", http_status=status, duration_ms=ms, tasks=len(items),
                      statuses=slog.status_counts(items.values()), result="show_gate" if selected else "no_tasks")
        return BatchResult("offers", selected) if selected else BatchResult("empty")

    async def rotation_verify(self, u: User, pending: tuple[SponsorOffer, ...]) -> BatchResult:
        items, unavailable = await self._rotation_verify_links(int(u.id), [o.link for o in pending])
        if items is None:
            return BatchResult("error", unavailable=unavailable)
        # Missing response entries are unconfirmed, not successful subscriptions.
        left = tuple(o for o in pending if items.get(o.link) not in DONE_STATUSES)
        return BatchResult("offers", left) if left else BatchResult("complete")

    @staticmethod
    def keyboard(links: list[str]) -> InlineKeyboardMarkup:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        rows = []
        for i, link in enumerate(links, 1):
            label = "🤖 Запустить бота" if "?start=" in link else "📢 Подписаться"
            rows.append([InlineKeyboardButton(text=f"{label} #{i}", url=link)])
        rows.append([InlineKeyboardButton(text="✅ Проверить", callback_data=CHECK_CB)])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _pass(self, uid: int, ttl: float) -> None:
        self._remember_pass(uid, time.time() + ttl)
        self._pending.pop(uid, None)

    async def check(self, u: User, force: bool = False) -> InlineKeyboardMarkup | None:
        """None — пользователь может пользоваться ботом; иначе клавиатура с заданиями."""
        uid = int(u.id)
        reset = False
        try:
            reset = self.db.one("SELECT 1 FROM sponsor_gate_reset WHERE user_id=? AND provider=?",
                                uid, "piarflow") is not None
        except Exception:  # noqa: BLE001
            reset = False
        if reset:
            self._pass_until.pop(uid, None)
            self._pending.pop(uid, None)
        if not force and not reset and self._pass_until.get(uid, 0) > time.time():
            slog.log_skip(log, _NET, "cache")
            return None
        pending = self._pending.get(uid)
        if force and pending:
            items = await self._verify(uid, pending)
            if items is None:
                self._pass(uid, ERROR_TTL)
                return None
            if reset:
                try:
                    self.db.exec("DELETE FROM sponsor_gate_reset WHERE user_id=? AND provider=?", uid, "piarflow")
                except Exception:  # noqa: BLE001
                    pass
            st = dict(items)
            left = [link for link in pending if st.get(link, "unsubscribed") not in DONE_STATUSES]
            if left:
                self._remember_pending(uid, left)
                return self.keyboard(left)
            self._pass(uid, PASS_TTL)
            return None
        body: dict[str, Any] = {"user_id": uid, "chat_id": uid}
        if self.max_sponsors:
            body["max_sponsors"] = self.max_sponsors
        http_status, data, ms = await self._post("/sponsors", body)
        if data is None:
            # 403 — пользователь не может выполнить задания, 404 — заданий нет
            self._pass(uid, NO_TASKS_TTL if http_status in (403, 404) else ERROR_TTL)
            return None
        if reset:
            try:
                self.db.exec("DELETE FROM sponsor_gate_reset WHERE user_id=? AND provider=?", uid, "piarflow")
            except Exception:  # noqa: BLE001
                pass
        items = self._items(data)
        # показанные раньше и уже выполненные — подтверждаем через /sponsors/check (там PiarFlow засчитывает)
        done_now = [link for link, s in items if s in DONE_STATUSES
                    and self._was_shown(uid, link) and not self._is_done(uid, link)]
        if done_now:
            await self._verify(uid, done_now)
        todo = [link for link, s in items if s not in DONE_STATUSES]
        if todo:
            self._mark_shown(uid, todo)
            self._remember_pending(uid, todo)
            result = "show_gate"
            kb: InlineKeyboardMarkup | None = self.keyboard(todo)
        else:
            result = "pass" if items else "no_tasks"
            self._pass(uid, PASS_TTL if items else NO_TASKS_TTL)
            kb = None
        slog.log_done(
            log, _NET, "/sponsors", http_status=http_status, duration_ms=ms,
            tasks=len(items), statuses=slog.status_counts(s for _, s in items), result=result,
        )
        return kb


def revert_completion(bot_dir, uid: int, link: str) -> None:
    """Drop the local completion so the gate shows again; does not change creator UNIQUE ops."""
    import sqlite3
    import time
    from pathlib import Path
    path = Path(bot_dir) / "bot.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.execute("DELETE FROM pf_done WHERE user_id=? AND link=?", (uid, link))
        conn.execute("DELETE FROM pf_shown WHERE user_id=? AND link=?", (uid, link))
        conn.execute(
            "INSERT OR REPLACE INTO sponsor_gate_reset(user_id,provider,reset_at) VALUES(?,?,?)",
            (uid, "piarflow", int(time.time())))
        conn.commit()
    finally:
        conn.close()

