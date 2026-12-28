"""ОП TGrass в дочернем боте: офферы из POST /offers и проверка подписки тем же запросом.

Засчитывается только оффер, который бот сам показал пользователю неподписанным и который потом
стал «subscribed». Фейки (по `/check` → is_fake) помечаются и не оплачиваются владельцу.
Записи попадают в таблицу tgrass_done, откуда их забирает конструктор.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp

from child import sponsor_log as slog
from child.db import ChildDB
from child.sponsor_proxy import SponsorProxy
from child.sponsor_rotation import MAX_SPONSORS, BatchResult, SponsorOffer, link_identity, select_offers, unavailable_http
from child.tgrass_contract import confirmed_fake, observed_price, offer_id, valid_offers

if TYPE_CHECKING:
    from aiogram.types import InlineKeyboardMarkup, User

log = logging.getLogger("child.tgrass")

PASS_TTL = 600        # прошёл ОП — не беспокоим 10 минут
NO_OFFERS_TTL = 300   # офферов нет — повторный запрос через 5 минут
ERROR_TTL = 120       # TGrass недоступен — пропускаем пользователя 2 минуты
CHECK_CB = "tg_chk"
TEXT = "📢 Чтобы пользоваться ботом, подпишитесь на спонсоров и нажмите «✅ Проверить»."
_NET = "tgrass"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tgrass_shown (
    user_id INTEGER NOT NULL,
    offer_id INTEGER NOT NULL,
    shown_at INTEGER NOT NULL,
    offer_link TEXT,
    observed_price TEXT,
    PRIMARY KEY (user_id, offer_id)
);
CREATE INDEX IF NOT EXISTS ix_tgrass_shown_at ON tgrass_shown(shown_at);
CREATE TABLE IF NOT EXISTS tgrass_done (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    offer_id INTEGER NOT NULL,
    fake INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    offer_link TEXT,
    observed_price TEXT,
    UNIQUE (user_id, offer_id)
);
CREATE TABLE IF NOT EXISTS sponsor_gate_reset (
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    reset_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, provider)
);
"""


class TGrassGate:
    def __init__(self, api_key: str, db: ChildDB, base_url: str = "https://tgrass.space", timeout: float = 10,
                 proxy_cfg: dict | None = None):
        self.api_key = api_key
        self.proxy = SponsorProxy.from_cfg(proxy_cfg)
        self.db = db
        self.base_url = (base_url or "https://tgrass.space").rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None
        self._pass_until: dict[int, float] = {}
        self._pass_limit = 5000
        with db.lock:
            db.conn.executescript(SCHEMA)
            _migrate_schema(db)


    def _remember_pass(self, uid: int, until: float) -> None:
        if len(self._pass_until) >= self._pass_limit:
            now = time.time()
            self._pass_until = {k: v for k, v in self._pass_until.items() if v > now}
            if len(self._pass_until) >= self._pass_limit:
                items = sorted(self._pass_until.items(), key=lambda kv: kv[1])
                self._pass_until = dict(items[-(self._pass_limit - 1):])
        self._pass_until[uid] = until

    async def _post(self, path: str, body: dict) -> tuple[dict | None, int, int]:
        """(data|None, http_status, duration_ms). Успешный done-лог — на стороне вызывающего."""
        if self.proxy is not None:
            slog.log_start(log, _NET, path)
            t0 = time.monotonic()
            status, data, err = await self.proxy.post("tgrass", path, body)
            ms = int((time.monotonic() - t0) * 1000)
            if err:
                slog.log_done(log, _NET, path, http_status=status, duration_ms=ms, error=err)
            return data, status, ms
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        slog.log_start(log, _NET, path)
        t0 = time.monotonic()
        try:
            async with self._session.post(self.base_url + path, json=body, headers={
                    "Auth": self.api_key, "accept": "application/json"}) as r:
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = None
                ms = int((time.monotonic() - t0) * 1000)
                if r.status != 200 or not isinstance(data, dict):
                    err = "bad_json" if r.status == 200 else "http"
                    slog.log_done(log, _NET, path, http_status=r.status, duration_ms=ms, error=err)
                    return None, r.status, ms
                return data, r.status, ms
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            ms = int((time.monotonic() - t0) * 1000)
            slog.log_done(log, _NET, path, http_status=0, duration_ms=ms, error=slog.classify_exc(e))
            return None, 0, ms

    async def close(self) -> None:
        if self.proxy is not None:
            await self.proxy.close()
        if self._session and not self._session.closed:
            await self._session.close()

    @staticmethod
    def user_body(u: User) -> dict[str, Any]:
        body: dict[str, Any] = {"tg_user_id": int(u.id), "is_premium": bool(u.is_premium),
                                "lang": (u.language_code or "ru")[:8]}
        if u.username:
            body["tg_login"] = u.username
        return body

    def _record(self, uid: int, offers: list[dict]) -> list[int]:
        """Запоминает показанные неподписанные офферы; возвращает id новых подписок на показанные."""
        ts = int(time.time())
        newly: list[int] = []
        with self.db.lock:
            for o in offers:
                oid = offer_id(o.get("offer_id"))
                if oid is None or type(o.get("subscribed")) is not bool:
                    continue
                shown = self.db.one("SELECT 1 FROM tgrass_shown WHERE user_id=? AND offer_id=?", uid, oid)
                if o.get("subscribed"):
                    if shown and not self.db.one("SELECT 1 FROM tgrass_done WHERE user_id=? AND offer_id=?", uid, oid):
                        newly.append(oid)
                elif not shown:
                    link = o.get("link")
                    if link_identity(link) is None:
                        continue
                    self.db.exec(
                        "INSERT OR IGNORE INTO tgrass_shown(user_id,offer_id,shown_at,offer_link,observed_price) "
                        "VALUES(?,?,?,?,?)", uid, oid, ts, link, observed_price(o.get("price")))
        return newly

    async def _confirm(self, uid: int, oid: int) -> tuple[str, bool]:
        data, http_status, ms = await self._post("/check", {"tg_user_id": uid, "offer_id": oid})
        if data is None:
            return "error", unavailable_http(http_status)
        st = data.get("status")
        if st not in ("subscribed", "not_subscribed", "user_not_found", "offer_not_found", "offer_expired"):
            st = "unknown"
        fake = confirmed_fake(data)
        label = f"{st}_fake" if fake and st == "subscribed" else st
        slog.log_done(
            log, _NET, "/check", http_status=http_status, duration_ms=ms, tasks=1,
            statuses=slog.status_counts([label]), result="confirmed" if fake is not None else "pending",
        )
        if fake is not None:
            self.db.exec(
                "INSERT OR IGNORE INTO tgrass_done(user_id,offer_id,fake,created_at,offer_link,observed_price) "
                "SELECT user_id,offer_id,?,?,offer_link,observed_price FROM tgrass_shown "
                "WHERE user_id=? AND offer_id=?", int(fake), int(time.time()), uid, oid)
            return "confirmed", False
        if st in ("offer_not_found", "offer_expired"):
            return "expired", False
        if st == "not_subscribed":
            return "pending", False
        return "error", False

    async def _complete(self, uid: int, offer_ids: list[int]) -> None:
        for oid in offer_ids:
            await self._confirm(uid, oid)

    async def _rotation_offers(self, u: User, limit: int):
        data, http_status, ms = await self._post("/offers", self.user_body(u) | {"offers_limit": limit})
        offers = valid_offers(data)
        if offers is None:
            if data is not None:
                slog.log_done(log, _NET, "/offers", http_status=http_status, duration_ms=ms, error="bad_json")
            return None, unavailable_http(http_status)
        slog.log_done(log, _NET, "/offers", http_status=http_status, duration_ms=ms, tasks=len(offers),
                      statuses=slog.status_counts("subscribed" if o["subscribed"] else "unsubscribed" for o in offers),
                      result="no_tasks" if not offers else "received")
        return offers, False

    async def rotation_fetch(self, u: User, limit: int) -> BatchResult:
        offers, unavailable = await self._rotation_offers(u, limit)
        if offers is None:
            return BatchResult("error", unavailable=unavailable)
        uid = int(u.id)
        # Recover confirmations from a prior batch, including pre-upgrade shown offers.
        await self._complete(uid, self._record(uid, [o for o in offers if o["subscribed"]])[:limit])
        candidates = []
        for o in offers:
            if o["subscribed"] or not isinstance(o.get("link"), str):
                continue
            label = "📢 Подписаться" if o.get("type") == "channel" else "🔗 Перейти"
            name = str(o.get("name") or "").strip()
            channel_id = o.get("channel_id")
            target = str(channel_id) if o.get("type") == "channel" and type(channel_id) in (str, int) else ""
            candidates.append(SponsorOffer(o["offer_id"], o["link"], f"{label}: {name}"[:60] if name else label, target))
        selected = select_offers(candidates, limit)
        if not selected:
            return BatchResult("empty")
        ids = {o.key for o in selected}
        self._record(uid, [o for o in offers if not o["subscribed"] and o["offer_id"] in ids])
        return BatchResult("offers", selected)

    async def rotation_verify(self, u: User, pending: tuple[SponsorOffer, ...]) -> BatchResult:
        # /offers remains the primary subscription check. Never add fresh offers to a pinned batch.
        offers, unavailable = await self._rotation_offers(u, MAX_SPONSORS)
        if offers is None:
            return BatchResult("error", unavailable=unavailable)
        by_id = {o["offer_id"]: o for o in offers}
        left = []
        confirmed = False
        errors = False
        network_error = False
        for offer in pending:
            if type(offer.key) is not int:
                return BatchResult("error")
            current = by_id.get(offer.key)
            if current is not None and not current["subscribed"]:
                left.append(offer)
                continue
            status, failed = await self._confirm(int(u.id), offer.key)
            if status == "confirmed":
                confirmed = True
            elif status == "expired":
                continue
            elif status == "pending":
                left.append(offer)
            else:
                errors = True
                network_error = network_error or failed
                if failed:
                    break
        if errors:
            return BatchResult("error", unavailable=network_error)
        if left:
            return BatchResult("offers", tuple(left))
        return BatchResult("complete" if confirmed else "empty")

    async def check(self, u: User, force: bool = False) -> InlineKeyboardMarkup | None:
        """None — пользователь может пользоваться ботом; иначе клавиатура с офферами."""
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        now = time.time()
        reset = _has_reset(self.db, int(u.id), "tgrass")
        if reset:
            self._pass_until.pop(int(u.id), None)
        if not force and not reset and self._pass_until.get(u.id, 0) > now:
            slog.log_skip(log, _NET, "cache")
            return None
        data, http_status, ms = await self._post("/offers", self.user_body(u))
        offers = valid_offers(data)
        if offers is None:
            self._remember_pass(u.id, now + ERROR_TTL)
            if data is not None:
                slog.log_done(log, _NET, "/offers", http_status=http_status, duration_ms=ms, error="bad_json")
            return None
        if reset:
            _clear_reset(self.db, int(u.id), "tgrass")
        api_status = data.get("status")
        offer_statuses = ["subscribed" if o.get("subscribed") else "unsubscribed" for o in offers]
        newly = self._record(u.id, offers)
        if newly:
            await self._complete(u.id, newly)
        kb: InlineKeyboardMarkup | None = None
        if api_status == "not_ok":
            rows = []
            for o in offers:
                if o.get("subscribed") or not isinstance(o.get("link"), str) or not o["link"].startswith(("https://", "http://")):
                    continue
                label = "📢 Подписаться" if o.get("type") == "channel" else "🔗 Перейти"
                name = str(o.get("name") or "").strip()
                rows.append([InlineKeyboardButton(text=f"{label}: {name}"[:60] if name else label, url=o["link"])])
            if rows:
                rows.append([InlineKeyboardButton(text="✅ Проверить", callback_data=CHECK_CB)])
                kb = InlineKeyboardMarkup(inline_keyboard=rows)
                result = "show_gate"
            else:
                result = "pass"
                self._remember_pass(u.id, now + PASS_TTL)
        elif api_status == "no_offers":
            result = "no_tasks"
            self._remember_pass(u.id, now + NO_OFFERS_TTL)
        else:
            result = "pass"
            self._remember_pass(u.id, now + PASS_TTL)
        slog.log_done(
            log, _NET, "/offers", http_status=http_status, duration_ms=ms, tasks=len(offers),
            statuses=slog.status_counts(offer_statuses), result=result,
        )
        return kb

def _migrate_schema(db: ChildDB) -> None:
    cols_shown = {r["name"] for r in db.conn.execute("PRAGMA table_info(tgrass_shown)")}
    if "offer_link" not in cols_shown:
        db.conn.execute("ALTER TABLE tgrass_shown ADD COLUMN offer_link TEXT")
    if "observed_price" not in cols_shown:
        db.conn.execute("ALTER TABLE tgrass_shown ADD COLUMN observed_price TEXT")
    cols_done = {r["name"] for r in db.conn.execute("PRAGMA table_info(tgrass_done)")}
    if "offer_link" not in cols_done:
        db.conn.execute("ALTER TABLE tgrass_done ADD COLUMN offer_link TEXT")
    if "observed_price" not in cols_done:
        db.conn.execute("ALTER TABLE tgrass_done ADD COLUMN observed_price TEXT")
    db.conn.execute(
        "CREATE TABLE IF NOT EXISTS sponsor_gate_reset ("
        "user_id INTEGER NOT NULL, provider TEXT NOT NULL, reset_at INTEGER NOT NULL, "
        "PRIMARY KEY (user_id, provider))")


def _has_reset(db: ChildDB, uid: int, provider: str) -> bool:
    try:
        return db.one("SELECT 1 FROM sponsor_gate_reset WHERE user_id=? AND provider=?", uid, provider) is not None
    except Exception:  # noqa: BLE001
        return False


def _clear_reset(db: ChildDB, uid: int, provider: str) -> None:
    try:
        db.exec("DELETE FROM sponsor_gate_reset WHERE user_id=? AND provider=?", uid, provider)
    except Exception:  # noqa: BLE001
        return


def revert_completion(bot_dir: Path, uid: int, offer_id: int) -> None:
    """Drop the local completion so the gate shows again; does not change creator UNIQUE ops."""
    import sqlite3
    path = Path(bot_dir) / "bot.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tgrass_shown)")}
        if "offer_link" not in cols:
            conn.execute("ALTER TABLE tgrass_shown ADD COLUMN offer_link TEXT")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tgrass_done)")}
        if "offer_link" not in cols:
            conn.execute("ALTER TABLE tgrass_done ADD COLUMN offer_link TEXT")
        conn.execute("DELETE FROM tgrass_done WHERE user_id=? AND offer_id=?", (uid, offer_id))
        conn.execute("DELETE FROM tgrass_shown WHERE user_id=? AND offer_id=?", (uid, offer_id))
        conn.execute(
            "INSERT OR REPLACE INTO sponsor_gate_reset(user_id,provider,reset_at) VALUES(?,?,?)",
            (uid, "tgrass", int(time.time())))
        conn.commit()
    finally:
        conn.close()


def completion_state(bot_dir: Path, uid: int, offer_id: int) -> dict:
    import sqlite3
    path = Path(bot_dir) / "bot.db"
    if not path.exists():
        return {"done": False}
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT 1 FROM tgrass_done WHERE user_id=? AND offer_id=?", (uid, offer_id)
        ).fetchone()
        return {"done": row is not None}
    except sqlite3.Error:
        return {"done": False}
    finally:
        conn.close()

